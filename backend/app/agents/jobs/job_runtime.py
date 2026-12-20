"""Foreground/background job ledger for context switch park (04 §12.5)."""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable
from typing import Any

from app.agents.jobs.job_affinity import JobDispatchPlan
from app.agents.jobs.job_chain import predecessor_failed, predecessor_unblocks_successors
from app.config import settings
from app.db import ToolContext
from app.services.phase_timing import log_phase

_log = logging.getLogger("memex.v2.jobs")
_registry_lock = threading.Lock()
_jobs: dict[str, dict[str, Any]] = {}
_by_thread: dict[str, list[str]] = {}
_cancel_events: dict[str, threading.Event] = {}
_resume_events: dict[str, threading.Event] = {}


class JobCancelled(Exception):
    """Raised at a cooperative checkpoint after a user has cancelled a background job."""


def new_job_id() -> str:
    from app.models import new_id

    return new_id("job")


def worker_handler(
    worker_kind: str,
) -> Callable[[ToolContext, str, dict[str, Any]], dict[str, Any]] | None:
    """Map worker kind → handler for background dispatch."""
    from app.agents import workers

    table: dict[str, Callable[..., dict[str, Any]]] = {
        "conversation": workers.conversation_worker,
        "gist": workers.gist_worker,
        "intradoc": workers.intradoc_worker,
        "link": workers.link_place_worker,
        "reorg": workers.reorg_recommend_worker,
        "retrieval": workers.retrieval_worker,
        "project_scope": workers.project_scope_worker,
        "scratch": workers.scratch_worker_with_context,
        "job_control": workers.job_control_worker,
    }
    fn = table.get(worker_kind)
    if fn is None:
        return None

    def _wrapped(ctx: ToolContext, text: str, context: dict[str, Any]) -> dict[str, Any]:
        if worker_kind in ("link", "reorg"):
            if worker_kind == "link":
                return workers.link_place_worker(ctx, context)
            return workers.reorg_recommend_worker(ctx, context)
        if worker_kind == "conversation":
            return workers.conversation_worker(ctx, text, context=context)
        return fn(ctx, text, context)

    return _wrapped


def checkpoint_job(context: dict[str, Any]) -> None:
    """Pause at worker-safe boundaries and raise if the job has been cancelled."""
    control = context.get("_job_control") or {}
    cancelled = control.get("cancel_event")
    resume = control.get("resume_event")
    if cancelled is None or resume is None:
        return
    while not resume.wait(timeout=0.1):
        if cancelled.is_set():
            raise JobCancelled
    if cancelled.is_set():
        raise JobCancelled


def _publish_job_update(job: dict[str, Any], source: str = "control") -> None:
    """Emit a ``job_update`` session event for UI subscribers."""
    from app.agents.session.session_events import publish_session_event

    publish_session_event(
        str(job.get("thread_id") or ""),
        {"type": "job_update", "job": job, "source": source},
    )


def _sleep_s() -> float:
    """Optional intradoc background throttle (see ``settings.INTRADOC_BG_SLEEP_S``)."""
    try:
        return max(0.0, float(settings.INTRADOC_BG_SLEEP_S))
    except ValueError:
        return 0.0


_OPEN_JOB_STATUSES = frozenset({"running", "paused", "awaiting_approval", "pending"})
_TERMINAL_JOB_STATUSES = frozenset(
    {"done", "error", "cancelled", "deleted", "dismissed", "resolved"}
)


def list_jobs(thread_id: str) -> list[dict[str, Any]]:
    """Return snapshots of all jobs registered for a thread (any status)."""
    with _registry_lock:
        ids = list(_by_thread.get(thread_id, []))
        return [dict(_jobs[jid]) for jid in ids if jid in _jobs]


def list_open_jobs(thread_id: str) -> list[dict[str, Any]]:
    """Return jobs still considered active (running, paused, pending, awaiting approval)."""
    return [job for job in list_jobs(thread_id) if job.get("status") in _OPEN_JOB_STATUSES]


def park_active_jobs(thread_id: str) -> list[dict[str, Any]]:
    """Mark running jobs paused when user starts a new foreground turn."""
    paused: list[dict[str, Any]] = []
    with _registry_lock:
        for jid in _by_thread.get(thread_id, []):
            job = _jobs.get(jid)
            if not job or job.get("status") != "running":
                continue
            job["status"] = "paused"
            _resume_events.setdefault(jid, threading.Event()).clear()
            paused.append(dict(job))
    if paused:
        from app.agents.session.session_plane import update_job_record_status

    for job in paused:
        update_job_record_status(
            thread_id,
            str(job["job_id"]),
            str(job["status"]),
            str(job.get("progress") or "paused"),
        )
        _publish_job_update(job, source="context_switch")
    return paused


def get_job(job_id: str) -> dict[str, Any] | None:
    """Lookup one job snapshot by id across all threads."""
    with _registry_lock:
        job = _jobs.get(job_id)
        return dict(job) if job else None


def control_job(
    thread_id: str,
    job_id: str,
    action: str,
    *,
    project_id: str | None = None,
) -> dict[str, Any]:
    """Pause, resume, cancel, or remove one job belonging to a thread."""
    if action not in {"pause", "resume", "cancel", "delete"}:
        raise ValueError(f"Unsupported job action: {action}")

    approval_id: str | None = None
    with _registry_lock:
        job = _jobs.get(job_id)
        if (
            not job
            or job.get("thread_id") != thread_id
            or (project_id is not None and job.get("project_id") != project_id)
        ):
            raise ValueError("Job not found in this thread")
        status = job.get("status")
        if action == "pause":
            if status != "running":
                raise ValueError("Only running jobs can be paused")
            job["status"] = "paused"
            job["progress"] = "paused by user"
            _resume_events.setdefault(job_id, threading.Event()).clear()
        elif action == "resume":
            if status != "paused":
                raise ValueError("Only paused jobs can be resumed")
            job["status"] = "running"
            job["progress"] = "resumed by user"
            _resume_events.setdefault(job_id, threading.Event()).set()
        elif action == "cancel":
            if status not in {"running", "paused", "awaiting_approval", "pending"}:
                raise ValueError("Only open jobs can be cancelled")
            job["status"] = "cancelled"
            job["progress"] = "cancelled by user"
            _cancel_events.setdefault(job_id, threading.Event()).set()
            _resume_events.setdefault(job_id, threading.Event()).set()
            approval_id = job.get("approval_id") or job.get("recommendation_id")
        else:
            if status in {"running", "paused", "awaiting_approval"}:
                raise ValueError("Cancel or finish an open job before deleting it")
            job["status"] = "deleted"
            job["progress"] = "removed from queue"
        snapshot = dict(job)

    if approval_id and action == "cancel":
        try:
            from app.db import get_store

            get_store().resolve_approval(approval_id, "dismiss")
        except Exception:  # noqa: BLE001 - cancelling the worker remains effective
            _log.exception("Failed to dismiss approval for cancelled job %s", job_id)

    from app.agents.session.session_plane import remove_job_record, update_job_record_status

    if action == "delete":
        with _registry_lock:
            _jobs.pop(job_id, None)
            ids = _by_thread.get(thread_id, [])
            _by_thread[thread_id] = [jid for jid in ids if jid != job_id]
            _cancel_events.pop(job_id, None)
            _resume_events.pop(job_id, None)
        remove_job_record(thread_id, job_id)
        from app.agents.session.session_events import publish_session_event

        publish_session_event(thread_id, {"type": "job_delete", "job_id": job_id})
        return snapshot

    update_job_record_status(thread_id, job_id, snapshot["status"], snapshot["progress"])
    if approval_id and action == "cancel":
        from app.agents.session.session_plane import resolve_job_records

        resolve_job_records(thread_id, [job_id], "cancel", approval_id=approval_id)
    _publish_job_update(snapshot)
    return snapshot


def resolve_approval_job(thread_id: str, approval_id: str, action: str) -> None:
    """Close the runtime/checkpoint job associated with a resolved approval."""
    resolved_ids: list[str] = []
    with _registry_lock:
        for jid in _by_thread.get(thread_id, []):
            job = _jobs.get(jid)
            if not job or approval_id not in {
                job.get("approval_id"),
                job.get("recommendation_id"),
            }:
                continue
            job["status"] = "done" if action == "approve" else "dismissed"
            job["approval_resolution"] = action
            job["progress"] = "approved" if action == "approve" else "dismissed"
            resolved_ids.append(jid)

    from app.agents.session.session_plane import resolve_job_records

    resolve_job_records(thread_id, resolved_ids, action, approval_id=approval_id)
    if action == "approve":
        schedule_pending_successors(thread_id)


def reconcile_pending_approvals(thread_id: str, pending_approval_ids: set[str]) -> None:
    """Drop stale awaiting-approval status when the approval is no longer pending."""
    resolved_ids: list[str] = []
    with _registry_lock:
        for jid in _by_thread.get(thread_id, []):
            job = _jobs.get(jid)
            if not job or job.get("status") != "awaiting_approval":
                continue
            approval_id = job.get("approval_id") or job.get("recommendation_id")
            if approval_id and approval_id not in pending_approval_ids:
                job["status"] = "resolved"
                job["progress"] = "approval resolved"
                resolved_ids.append(jid)

    if resolved_ids:
        from app.agents.session.session_plane import resolve_job_records

        resolve_job_records(thread_id, resolved_ids, "resolved")


def resume_job(job_id: str) -> dict[str, Any] | None:
    """Mark a paused registry job running and signal its resume event (legacy resume path)."""
    with _registry_lock:
        job = _jobs.get(job_id)
        if not job:
            return None
        job["status"] = "running"
        job["progress"] = "resumed"
        _resume_events.setdefault(job_id, threading.Event()).set()
        return dict(job)


def _finish_job(job_id: str, output: dict[str, Any], *, project_id: str | None = None) -> None:
    """Terminalize a job, persist history, observer ingest, and chain successor scheduling."""
    job_snapshot: dict[str, Any] | None = None
    with _registry_lock:
        job = _jobs.get(job_id)
        if not job or job.get("status") in {"cancelled", "deleted"}:
            return
        awaiting = bool(output.get("approval_id")) and output.get("approval_type") == "reorg"
        job["status"] = (
            "error" if output.get("error") else "awaiting_approval" if awaiting else "done"
        )
        job["output"] = output
        job["progress"] = output.get("reply", "")
        if awaiting and output.get("approval_id"):
            job["recommendation_id"] = output.get("approval_id")
            job["approval_id"] = output.get("approval_id")
        job_snapshot = dict(job)
        pid = project_id or job.get("project_id")
        tid = job.get("thread_id")

    if job_snapshot:
        started = job_snapshot.get("started_at_monotonic")
        if started is not None:
            log_phase(
                str(job_snapshot.get("worker") or "job"),
                "job_total",
                (time.monotonic() - float(started)) * 1000,
                job_id=job_snapshot.get("job_id"),
                status=job_snapshot.get("status"),
            )
        _log.info(
            "job_status job_id=%s worker=%s status=%s thread_id=%s project_id=%s",
            job_snapshot.get("job_id"),
            job_snapshot.get("worker"),
            job_snapshot.get("status"),
            job_snapshot.get("thread_id"),
            pid or job_snapshot.get("project_id"),
        )
        if tid:
            from app.agents.session.session_plane import upsert_job_history

            upsert_job_history(tid, job_snapshot)

    if job_snapshot and pid and tid:
        from app.agents.session.session_plane import observer_ingest_job

        observer_ingest_job(
            project_id=pid,
            thread_id=tid,
            job=job_snapshot,
            worker_output=output,
        )

    if tid and predecessor_unblocks_successors(job_snapshot or {}):
        schedule_pending_successors(tid)
    elif tid and job_snapshot and predecessor_failed(job_snapshot):
        cancel_pending_dependents(tid, str(job_id))


def schedule_pending_successors(thread_id: str) -> None:
    """Start pending jobs whose predecessors are all done."""
    from app.agents.jobs.job_chain import (
        all_predecessors_satisfied,
        materialize_successor_context,
    )
    from app.db import ToolContext, get_store

    with _registry_lock:
        jobs_list = [dict(_jobs[jid]) for jid in _by_thread.get(thread_id, []) if jid in _jobs]
    job_by_id = {str(j["job_id"]): j for j in jobs_list}
    pending = [j for j in jobs_list if j.get("status") == "pending"]
    for job in pending:
        blockers = list(job.get("blocked_by_job_ids") or [])
        if not blockers:
            continue
        ok, _reason = all_predecessors_satisfied(blockers, job_by_id)
        if not ok:
            continue
        preds = [job_by_id[pid] for pid in blockers if pid in job_by_id]
        materialized, err = materialize_successor_context(job, preds)
        if err or not materialized:
            _fail_pending_job(str(job["job_id"]), err or "materialization failed")
            continue
        jid = str(job["job_id"])
        pid = str(job.get("project_id") or "")
        worker_kind = str(job.get("worker") or job.get("kind") or "")
        text = str(job.get("request_text") or job.get("label") or "")
        fn = worker_handler(worker_kind)
        if not fn:
            _fail_pending_job(jid, f"unknown worker {worker_kind}")
            continue
        ctx = ToolContext(project_id=pid, thread_id=thread_id, store=get_store())
        _activate_pending_job(jid, materialized, ctx, text, fn)


def cancel_pending_dependents(thread_id: str, failed_job_id: str) -> None:
    """Cancel pending jobs that listed ``failed_job_id`` as a blocker."""
    with _registry_lock:
        for jid in _by_thread.get(thread_id, []):
            job = _jobs.get(jid)
            if not job or job.get("status") != "pending":
                continue
            blockers = job.get("blocked_by_job_ids") or []
            if failed_job_id not in blockers:
                continue
            job["status"] = "cancelled"
            job["progress"] = "blocked predecessor failed"
            snap = dict(job)
            _publish_job_update(snap, source="chain")
            from app.agents.session.session_plane import upsert_job_history

            upsert_job_history(thread_id, snap)


def _fail_pending_job(job_id: str, message: str) -> None:
    """Mark a pending job errored when materialization or activation fails."""
    with _registry_lock:
        job = _jobs.get(job_id)
        if not job:
            return
        job["status"] = "error"
        job["progress"] = message[:400]
        job["output"] = {"reply": message, "graph_write": False, "error": True}
        snap = dict(job)
        tid = job.get("thread_id")
    if tid:
        from app.agents.session.session_plane import upsert_job_history

        upsert_job_history(str(tid), snap)
    _publish_job_update(snap, source="chain")


def _activate_pending_job(
    job_id: str,
    dispatch_context: dict[str, Any],
    ctx: ToolContext,
    text: str,
    worker_fn: Callable[[ToolContext, str, dict], dict],
) -> None:
    """Flip a pending job to running and start its worker on a background thread."""
    worker_kind = ""
    thread_id = ""
    pid = ""
    with _registry_lock:
        job = _jobs.get(job_id)
        if not job or job.get("status") != "pending":
            return
        worker_kind = str(job.get("worker") or job.get("kind") or "")
        thread_id = str(job.get("thread_id") or "")
        pid = str(job.get("project_id") or "")
        job["status"] = "running"
        job["progress"] = "running"
        job["materialized_context"] = dispatch_context
        _cancel_events.setdefault(job_id, threading.Event()).clear()
        _resume_events.setdefault(job_id, threading.Event()).set()
        record = dict(job)

    from app.agents.session.session_plane import upsert_job_history

    upsert_job_history(thread_id, record)
    _publish_job_update(record, source="chain")

    dispatch_ctx = dict(dispatch_context)
    dispatch_ctx.pop("graph_candidates", None)
    dispatch_ctx.setdefault("affinity_key", record.get("affinity_key"))
    if worker_kind == "link":
        from app.agents.routing.context_preprocessor import (
            graph_candidates_for_supervisor,
            graph_candidates_merged_with_node_ids,
        )
        from app.agents.routing.routing_payload import needs_full_graph_candidates
        from app.agents.routing.turn_dispatch import normalize_link_decision
        from app.llm.schemas import WorkerRoute

        cap = 80 if needs_full_graph_candidates(dispatch_ctx) else 15
        base_candidates = graph_candidates_for_supervisor(ctx.store, ctx.project_id, limit=cap)
        resolved = (dispatch_ctx.get("resolved_refs") or {}).get("node_ids") or []
        dispatch_ctx["graph_candidates"] = graph_candidates_merged_with_node_ids(
            ctx.store,
            ctx.project_id,
            base_candidates,
            [str(nid) for nid in resolved],
        )

        from app.agents.routing.dispatch_context import apply_dispatch_root, dispatch_root_id

        raw_decision = dispatch_ctx.get("supervisor_decision") or {}
        if isinstance(raw_decision, dict):
            root_id = dispatch_root_id(dispatch_ctx)
            target_ids = raw_decision.get("target_ids") or []
            if raw_decision:
                route = WorkerRoute(
                    worker="link",
                    intent=str(raw_decision.get("intent") or "link"),
                    dispatch=bool(raw_decision.get("dispatch", True)),
                    **{
                        k: v
                        for k, v in raw_decision.items()
                        if k not in {"worker", "intent", "dispatch"}
                    },
                )
                normalized = normalize_link_decision(
                    route,
                    dispatch_ctx,
                    utterance=text,
                )
                dispatch_ctx["supervisor_decision"] = normalized.model_dump()
                if normalized.root_id:
                    dispatch_ctx = apply_dispatch_root(dispatch_ctx, normalized.root_id)
            elif root_id and target_ids:
                dispatch_ctx["supervisor_decision"] = {
                    **raw_decision,
                    "worker": "link",
                    "intent": "link",
                    "dispatch": True,
                    "root_id": root_id,
                    "target_ids": target_ids,
                }
                dispatch_ctx = apply_dispatch_root(dispatch_ctx, str(root_id))

    def _run() -> None:
        """Thread entrypoint wrapping ``_execute_worker_thread`` for this pending activation."""
        _execute_worker_thread(
            job_id=job_id,
            worker_kind=worker_kind,
            thread_id=thread_id,
            project_id=pid,
            ctx=ctx,
            text=text,
            dispatch_ctx=dispatch_ctx,
            worker_fn=worker_fn,
        )

    threading.Thread(target=_run, daemon=True).start()


def _execute_worker_thread(
    *,
    job_id: str,
    worker_kind: str,
    thread_id: str,
    project_id: str,
    ctx: ToolContext,
    text: str,
    dispatch_ctx: dict[str, Any],
    worker_fn: Callable[[ToolContext, str, dict], dict],
) -> None:
    """Run one worker with cancel/resume events, optional intradoc sleep, and finish handling."""
    with _registry_lock:
        cancel_event = _cancel_events.setdefault(job_id, threading.Event())
        resume_event = _resume_events.setdefault(job_id, threading.Event())
        job_row = _jobs.get(job_id)
        if job_row is not None:
            job_row["started_at_monotonic"] = time.monotonic()

    def checkpoint() -> None:
        """Cooperative pause/cancel hook injected into worker ``_job_control``."""
        control_context = {
            **dispatch_ctx,
            "_job_control": {
                "cancel_event": cancel_event,
                "resume_event": resume_event,
            },
        }
        checkpoint_job(control_context)

    output: dict[str, Any] = {}
    try:
        checkpoint()
        sleep_s = _sleep_s()
        sleep_until = time.monotonic() + (sleep_s if worker_kind == "intradoc" else 0)
        while time.monotonic() < sleep_until:
            checkpoint()
            time.sleep(min(0.1, sleep_until - time.monotonic()))
        worker_context = {
            **dispatch_ctx,
            "_job_control": {
                "cancel_event": cancel_event,
                "resume_event": resume_event,
                "checkpoint": checkpoint,
            },
        }
        output = worker_fn(ctx, text, worker_context)
        checkpoint()
        _finish_job(job_id, output, project_id=project_id)
    except JobCancelled:
        approval_id = output.get("approval_id")
        if approval_id:
            try:
                ctx.store.resolve_approval(str(approval_id), "dismiss")
            except Exception:  # noqa: BLE001
                _log.exception("Failed to dismiss approval for cancelled job %s", job_id)
        with _registry_lock:
            job = _jobs.get(job_id)
            if job and job.get("status") != "deleted":
                job["status"] = "cancelled"
                job["progress"] = "cancelled by user"
                snapshot = dict(job)
            else:
                snapshot = None
        if snapshot:
            from app.agents.session.session_plane import (
                update_job_record_status,
                upsert_job_history,
            )

            update_job_record_status(thread_id, job_id, snapshot["status"], snapshot["progress"])
            upsert_job_history(thread_id, snapshot)
            _publish_job_update(snapshot)
            cancel_pending_dependents(thread_id, job_id)
    except Exception as exc:  # noqa: BLE001
        _finish_job(
            job_id,
            {"reply": str(exc), "graph_write": False, "error": True},
            project_id=project_id,
        )


def create_pending_job(
    *,
    thread_id: str,
    project_id: str,
    worker_kind: str,
    text: str,
    dispatch_context: dict[str, Any],
    blocked_by_job_ids: list[str] | None = None,
    affinity_key: str = "",
    chain_meta: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Register a dependency-blocked job in the thread ledger without starting it yet."""
    from app.agents.jobs.job_chain import would_create_cycle

    blockers = [str(x) for x in (blocked_by_job_ids or []) if x]
    job_id = new_job_id()
    with _registry_lock:
        if would_create_cycle(
            new_job_id=job_id,
            blocked_by_job_ids=blockers,
            jobs=_jobs,
        ):
            raise ValueError("Pending job would create a dependency cycle")
        for pid in blockers:
            pred = _jobs.get(pid)
            if not pred or pred.get("thread_id") != thread_id:
                raise ValueError(f"Unknown predecessor job {pid}")
        key = affinity_key or f"{worker_kind}:{project_id}"
        record: dict[str, Any] = {
            "job_id": job_id,
            "kind": worker_kind,
            "worker": worker_kind,
            "label": (text or worker_kind)[:80],
            "request_text": (text or "")[:4000],
            "status": "pending",
            "thread_id": thread_id,
            "project_id": project_id,
            "progress": "pending",
            "affinity_key": key,
            "blocked_by_job_ids": blockers,
            "successor_job_ids": [],
            "dispatch_context": dispatch_context,
            "chain_meta": chain_meta or {"created_by": "chain"},
            "edit_revision": 0,
        }
        parent_turn = dispatch_context.get("turn_id")
        if parent_turn:
            record["parent_turn_id"] = str(parent_turn)
        _jobs[job_id] = record
        _by_thread.setdefault(thread_id, []).append(job_id)
        for pid in blockers:
            pred = _jobs.get(pid)
            if not pred:
                continue
            succ = list(pred.get("successor_job_ids") or [])
            if job_id not in succ:
                succ.append(job_id)
            pred["successor_job_ids"] = succ
        snapshot = dict(record)

    from app.agents.session.session_plane import upsert_job_history

    upsert_job_history(thread_id, snapshot)
    _publish_job_update(snapshot, source="pending")
    return snapshot


def update_pending_job(
    thread_id: str,
    job_id: str,
    *,
    project_id: str | None = None,
    label: str | None = None,
    request_text: str | None = None,
    dispatch_context_patch: dict[str, Any] | None = None,
    edit_revision: int | None = None,
) -> dict[str, Any]:
    """Edit label, request text, or dispatch context on a pending job (optimistic revision)."""
    with _registry_lock:
        job = _jobs.get(job_id)
        if (
            not job
            or job.get("thread_id") != thread_id
            or (project_id is not None and job.get("project_id") != project_id)
        ):
            raise ValueError("Job not found in this thread")
        if job.get("status") != "pending":
            raise ValueError("Only pending jobs can be edited")
        if edit_revision is not None and int(job.get("edit_revision") or 0) != edit_revision:
            raise ValueError("Job was updated elsewhere; refresh and retry")
        if label is not None:
            job["label"] = label[:80]
        if request_text is not None:
            job["request_text"] = request_text[:4000]
        if dispatch_context_patch:
            base = dict(job.get("dispatch_context") or {})
            for key, val in dispatch_context_patch.items():
                if key == "supervisor_decision" and isinstance(val, dict):
                    merged = dict(base.get("supervisor_decision") or {})
                    merged.update(val)
                    base["supervisor_decision"] = merged
                elif key == "custom_fields" and isinstance(val, dict):
                    merged = dict(base.get("custom_fields") or {})
                    merged.update(val)
                    base["custom_fields"] = merged
                else:
                    base[key] = val
            job["dispatch_context"] = base
        job["edit_revision"] = int(job.get("edit_revision") or 0) + 1
        snapshot = dict(job)

    from app.agents.session.session_plane import upsert_job_history

    upsert_job_history(thread_id, snapshot)
    _publish_job_update(snapshot, source="pending_edit")
    return snapshot


def run_pending_job(
    thread_id: str,
    job_id: str,
    *,
    project_id: str | None = None,
) -> dict[str, Any]:
    """Manually start a pending job after predecessors finish and context materializes."""
    from app.agents.jobs.job_chain import all_predecessors_satisfied, materialize_successor_context
    from app.db import ToolContext, get_store

    with _registry_lock:
        job = _jobs.get(job_id)
        if (
            not job
            or job.get("thread_id") != thread_id
            or (project_id is not None and job.get("project_id") != project_id)
        ):
            raise ValueError("Job not found in this thread")
        if job.get("status") != "pending":
            raise ValueError("Only pending jobs can be started with run")
        snapshot = dict(job)

    jobs_list = list_jobs(thread_id)
    job_by_id = {str(j["job_id"]): j for j in jobs_list}
    blockers = list(snapshot.get("blocked_by_job_ids") or [])
    ok, reason = all_predecessors_satisfied(blockers, job_by_id)
    if not ok:
        raise ValueError(f"Cannot run yet: {reason}")

    preds = [job_by_id[pid] for pid in blockers if pid in job_by_id]
    dispatch_context = dict(snapshot.get("dispatch_context") or {})
    if preds:
        materialized, err = materialize_successor_context(snapshot, preds)
        if err or not materialized:
            raise ValueError(err or "materialization failed")
        dispatch_context = materialized
    elif blockers:
        raise ValueError("Missing predecessor jobs")

    worker_kind = str(snapshot.get("worker") or snapshot.get("kind") or "")
    fn = worker_handler(worker_kind)
    if not fn:
        raise ValueError(f"Unknown worker {worker_kind}")
    ctx = ToolContext(
        project_id=str(snapshot.get("project_id") or ""),
        thread_id=thread_id,
        store=get_store(),
    )
    text = str(snapshot.get("request_text") or snapshot.get("label") or "")
    _activate_pending_job(job_id, dispatch_context, ctx, text, fn)
    updated = get_job(job_id)
    return updated or snapshot


def dispatch_background_worker(
    *,
    thread_id: str,
    worker_kind: str,
    ctx: ToolContext,
    text: str,
    context: dict,
    worker_fn: Callable[[ToolContext, str, dict], dict],
    project_id: str | None = None,
    plan: JobDispatchPlan | None = None,
) -> dict[str, Any] | None:
    """Create or update a running background job per ``JobDispatchPlan`` and spawn its thread."""
    if plan is not None and plan.action == "skip":
        return None

    pid = project_id or ctx.project_id
    affinity_key = (plan.affinity_key if plan else "") or f"{worker_kind}:{pid}"
    dispatch_ctx = dict(context)
    dispatch_ctx["affinity_key"] = affinity_key
    if plan and plan.approval_id:
        dispatch_ctx["approval_id"] = plan.approval_id
    if plan and plan.action == "update":
        dispatch_ctx["job_update"] = True

    job_id: str
    if plan and plan.action == "update" and plan.job_id:
        job_id = plan.job_id
        with _registry_lock:
            job = _jobs.get(job_id)
            if job:
                job["status"] = "running"
                job["label"] = (text or worker_kind)[:80]
                job["request_text"] = (text or "")[:4000]
                job["affinity_key"] = affinity_key
                if plan.approval_id:
                    job["approval_id"] = plan.approval_id
                record = dict(job)
                _cancel_events.setdefault(job_id, threading.Event()).clear()
                _resume_events.setdefault(job_id, threading.Event()).set()
            else:
                job_id = new_job_id()
                record = _new_job_record(job_id, worker_kind, thread_id, pid, text, affinity_key)
                _jobs[job_id] = record
                _by_thread.setdefault(thread_id, []).append(job_id)
                _cancel_events[job_id] = threading.Event()
                _resume_events[job_id] = threading.Event()
                _resume_events[job_id].set()
    else:
        job_id = new_job_id()
        record = _new_job_record(job_id, worker_kind, thread_id, pid, text, affinity_key)
        parent_turn = dispatch_ctx.get("turn_id")
        if parent_turn:
            record["parent_turn_id"] = parent_turn
        with _registry_lock:
            _jobs[job_id] = record
            _by_thread.setdefault(thread_id, []).append(job_id)
            _cancel_events[job_id] = threading.Event()
            _resume_events[job_id] = threading.Event()
            _resume_events[job_id].set()

    def _run() -> None:
        """Thread entrypoint for a freshly dispatched background worker."""
        _execute_worker_thread(
            job_id=job_id,
            worker_kind=worker_kind,
            thread_id=thread_id,
            project_id=pid,
            ctx=ctx,
            text=text,
            dispatch_ctx=dispatch_ctx,
            worker_fn=worker_fn,
        )

    _log.info(
        "job_start job_id=%s worker=%s thread_id=%s project_id=%s",
        job_id,
        worker_kind,
        thread_id,
        pid,
    )
    from app.agents.session.session_plane import upsert_job_history

    upsert_job_history(thread_id, dict(record))
    threading.Thread(target=_run, daemon=True).start()
    return dict(record)


def _new_job_record(
    job_id: str,
    worker_kind: str,
    thread_id: str,
    project_id: str,
    text: str,
    affinity_key: str,
) -> dict[str, Any]:
    """Build an in-memory running-job record before registry insertion."""
    return {
        "job_id": job_id,
        "kind": worker_kind,
        "label": (text or worker_kind)[:80],
        "request_text": (text or "")[:4000],
        "status": "running",
        "worker": worker_kind,
        "thread_id": thread_id,
        "project_id": project_id,
        "progress": "running",
        "affinity_key": affinity_key,
    }


def start_background_worker(
    *,
    thread_id: str,
    worker_kind: str,
    ctx: ToolContext,
    text: str,
    context: dict,
    worker_fn: Callable[[ToolContext, str, dict], dict],
    project_id: str | None = None,
) -> dict[str, Any]:
    """Convenience wrapper that always creates a new background job with default affinity."""
    plan = JobDispatchPlan(
        action="create", affinity_key=f"{worker_kind}:{project_id or ctx.project_id}"
    )
    result = dispatch_background_worker(
        thread_id=thread_id,
        worker_kind=worker_kind,
        ctx=ctx,
        text=text,
        context=context,
        worker_fn=worker_fn,
        project_id=project_id,
        plan=plan,
    )
    assert result is not None
    return result


def start_background_intradoc(
    *,
    thread_id: str,
    ctx: ToolContext,
    text: str,
    context: dict,
    worker_fn: Callable[[ToolContext, str, dict], dict],
) -> dict[str, Any]:
    """Start an intradoc deep-read worker in the background for the active project."""
    return start_background_worker(
        thread_id=thread_id,
        worker_kind="intradoc",
        ctx=ctx,
        text=text,
        context=context,
        worker_fn=worker_fn,
        project_id=ctx.project_id,
    )
