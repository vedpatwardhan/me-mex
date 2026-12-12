"""Supervisor completion budget and binding hints (no post-LLM plan synthesis)."""

from __future__ import annotations

from typing import Any

from app.agents.dispatch_materializer import ordered_field_references
from app.config import settings
from app.llm.schemas import DispatchTask, WorkerRoute

_SOURCE_WORKERS = frozenset({"gist", "intradoc", "link", "reorg", "retrieval"})


def routing_binding_hints(context: dict[str, Any] | None) -> dict[str, Any]:
    fields = (context or {}).get("custom_fields") or {}
    session = (context or {}).get("session_state") or {}
    url_field_rows = [
        {"field": name, "reference": ref} for name, ref in ordered_field_references(fields)
    ]
    job_rows: list[dict[str, str]] = []
    for bucket in ("active_jobs", "recent_jobs"):
        for job in session.get(bucket) or []:
            job_id = job.get("job_id")
            if not job_id:
                continue
            job_rows.append(
                {
                    "job_id": str(job_id),
                    "worker": str(job.get("worker") or ""),
                    "status": str(job.get("status") or ""),
                    "label": str(job.get("label") or "")[:120],
                }
            )
    crowded = (context or {}).get("reorg_hub_candidates") or []
    link_target_rows: list[dict[str, str]] = []
    for node in (context or {}).get("graph_candidates") or []:
        if not node.get("id"):
            continue
        kind = str(node.get("node_kind") or "")
        if kind in {"CONCEPT_M", "INSIGHT", "HUB"}:
            link_target_rows.append(
                {
                    "id": str(node["id"]),
                    "title": str(node.get("title") or "")[:180],
                    "node_kind": kind,
                }
            )
    pending_rows: list[dict[str, Any]] = []
    for job in session.get("pending_jobs") or []:
        job_id = job.get("job_id")
        if job_id:
            pending_rows.append(
                {
                    "job_id": str(job_id),
                    "worker": str(job.get("worker") or ""),
                    "status": str(job.get("status") or ""),
                    "blocked_by_job_ids": list(job.get("blocked_by_job_ids") or []),
                }
            )
    return {
        "url_field_rows": url_field_rows,
        "job_rows": job_rows,
        "pending_job_rows": pending_rows,
        "crowded_hub_rows": crowded,
        "link_target_rows": link_target_rows,
    }


def _url_count(context: dict[str, Any] | None) -> int:
    fields = (context or {}).get("custom_fields") or {}
    return len(ordered_field_references(fields))


def _active_job_count(context: dict[str, Any] | None) -> int:
    session = (context or {}).get("session_state") or {}
    return len(session.get("active_jobs") or [])


def plan_incomplete(decision: WorkerRoute, context: dict[str, Any] | None) -> bool:
    """True when Supervisor output likely failed multi-action planning (tests/logging only)."""
    tasks = decision.dispatch_tasks or []
    if tasks:
        return False

    if decision.fan_out_same_worker and decision.dispatch and decision.worker in _SOURCE_WORKERS:
        return False

    if decision.multi_action and not tasks and not decision.fan_out_same_worker:
        return True

    url_count = _url_count(context)
    if url_count >= 2:
        if decision.worker == "conversation" and not decision.dispatch and decision.reply:
            return True
        if (
            decision.dispatch
            and decision.worker in _SOURCE_WORKERS
            and (decision.source_field or decision.source_reference)
        ):
            return True

    return bool(
        _active_job_count(context) >= 2
        and decision.worker == "job_control"
        and decision.intent == "job_control"
        and not tasks
    )


def supervisor_completion_floor() -> int:
    """Minimum completion budget for WorkerRoute JSON."""
    explicit = int(getattr(settings, "SUPERVISOR_COMPLETION_FLOOR", 0) or 0)
    if explicit > 0:
        return explicit
    name = (settings.LLM_MODEL_NAME or "").lower()
    if "3-3b" in name or "3b" in name:
        return 768
    return 1024


def supervisor_completion_cap() -> int:
    return int(getattr(settings, "SUPERVISOR_COMPLETION_MAX_TOKENS", 2048) or 2048)


def supervisor_max_tokens(context: dict[str, Any] | None) -> int:
    url_count = _url_count(context)
    job_count = _active_job_count(context)
    session = (context or {}).get("session_state") or {}
    pending_count = len(session.get("pending_jobs") or [])
    scale = max(
        url_count, job_count, pending_count, len((context or {}).get("custom_fields") or {})
    )
    if (context or {}).get("dock_turn"):
        scale = max(scale, 2)
    if scale < 2:
        floor = supervisor_completion_floor()
        if (context or {}).get("dock_turn"):
            return max(floor, 1280)
        return floor
    scaled = min(supervisor_completion_cap(), max(768, 192 * scale))
    floor = supervisor_completion_floor()
    if scale >= 2:
        floor = max(floor, 1024)
    if scale >= 3:
        floor = max(floor, 1280)
    return min(supervisor_completion_cap(), max(scaled, floor))


def resolve_link_targets_from_binding_hints(
    decision: WorkerRoute,
    context: dict[str, Any] | None,
) -> WorkerRoute:
    """Fill missing link target_ids from routing_binding_hints when exactly one hub exists."""
    hints = routing_binding_hints(context)
    rows = hints.get("link_target_rows") or []
    if len(rows) != 1:
        return decision
    hub_id = str(rows[0]["id"])

    def _patch_task(task: DispatchTask) -> DispatchTask:
        if task.worker != "link" or task.intent != "link" or task.target_ids:
            return task
        return task.model_copy(update={"target_ids": [hub_id]})

    if decision.dispatch_tasks:
        tasks = [_patch_task(t) for t in decision.dispatch_tasks]
        return decision.model_copy(update={"dispatch_tasks": tasks})

    if (
        decision.worker == "link"
        and decision.intent == "link"
        and decision.dispatch
        and not decision.target_ids
        and not decision.target_id
    ):
        return decision.model_copy(update={"target_ids": [hub_id]})
    return decision


def should_append_supervisor_reply(decision: WorkerRoute, *, had_executable_tasks: bool) -> bool:
    """Narrow clarify only when tasks were dispatched and reply supplements partial plan."""
    if not had_executable_tasks or not decision.reply:
        return False
    return bool(decision.dispatch_tasks)
