"""Materialize Supervisor plans and enqueue jobs (turn LangGraph execution nodes)."""

from __future__ import annotations

from typing import Any

from app.agents.jobs import job_runtime
from app.agents.jobs.job_affinity import (
    JobDispatchPlan,
    affinity_key_for_worker,
    resolve_job_dispatch,
)
from app.agents.jobs.job_chain_resolve import resolve_chain_blockers, should_create_pending_job
from app.agents.jobs.job_runtime import worker_handler
from app.agents.routing.dispatch_materializer import materialize_dispatches
from app.agents.routing.source_reference import resolve_source_reference
from app.agents.routing.supervisor_prep import plan_incomplete, plan_needs_foreground_dispatch
from app.agents.routing.turn_dispatch import needs_foreground_dispatch, normalize_link_decision
from app.agents.session.session_plane import record_routing_source
from app.agents.turn.context import dispatch_snapshot
from app.agents.turn.conversation_utterance import UtteranceIntent
from app.agents.turn.journal import append_turn_effect
from app.agents.turn.state import TurnState
from app.agents.workers import job_control_worker
from app.db import ToolContext, get_store
from app.llm.schemas import SupervisorPlan, WorkerRoute


def _clarify_payload(
    *,
    error_code: str,
    detail: dict[str, Any] | None = None,
    route: str,
) -> dict[str, Any]:
    return {"error_code": error_code, "detail": detail or {}, "route": route}


def materialize_dispatches_node(state: TurnState) -> dict[str, Any]:
    """Expand ``dispatch_tasks``; normalize links; run job_control synchronously."""
    store = get_store()
    project_id = state["project_id"]
    thread_id = state["thread_id"]
    turn_id = state.get("turn_id") or ""
    turn_context = state["turn_context"]
    decision = SupervisorPlan.model_validate(state.get("supervisor_decision") or {})
    effective_text = state.get("effective_text") or state["text"]
    scope_blocked = bool(state.get("scope_blocked"))
    project = store.get_project(project_id)

    if decision.source_error in {"link_resolution", "supervisor_invoke_failed"}:
        return {
            **state,
            "turn_outcome": "clarify",
            "clarify": _clarify_payload(
                error_code=str(decision.source_error),
                detail={"message": str(decision.reply or "")},
                route=(
                    "link_clarification"
                    if decision.source_error == "link_resolution"
                    else "supervisor_invoke_failed"
                ),
            ),
        }

    dispatch = plan_needs_foreground_dispatch(decision, scope_blocked=scope_blocked)
    fields = turn_context.get("custom_fields") or {}
    session_jobs = turn_context.get("session_state") or {}
    expanded = materialize_dispatches(
        decision,
        effective_text=effective_text,
        custom_fields=fields,
        session_jobs=session_jobs,
        dispatch_allowed=dispatch,
        project_id=project_id,
        introduction=project.introduction or "",
        routing_context=turn_context,
    )
    if expanded.clarification:
        clar = expanded.clarification
        detail = dict(clar.detail)
        if clar.code == "supervisor_source_error" and detail.get("message"):
            detail.setdefault("supervisor_message", detail.pop("message"))
        return {
            **state,
            "turn_outcome": "clarify",
            "clarify": _clarify_payload(
                error_code=clar.code,
                detail=detail,
                route="multi_source_clarification",
            ),
        }

    dispatch_decisions: list[WorkerRoute] = []
    for sub in expanded.decisions:
        if sub.worker == "link" and sub.intent == "create_link":
            sub = normalize_link_decision(
                sub,
                turn_context,
                store=store,
                project_id=project_id,
                utterance=effective_text,
            )
            if sub.source_error == "link_resolution":
                return {
                    **state,
                    "turn_outcome": "clarify",
                    "clarify": _clarify_payload(
                        error_code="link_resolution",
                        detail={"message": str(sub.content or "")},
                        route="link_clarification",
                    ),
                }
        dispatch_decisions.append(sub)

    ctx = ToolContext(project_id=project_id, thread_id=thread_id, store=store)
    job_control_results: list[dict[str, Any]] = []
    last_job_control: dict[str, Any] = {}
    reorg_sync_results: list[dict[str, Any]] = []
    sync_graph_write = False
    sync_dispatched_worker: str | None = None
    from app.llm.schemas import JOB_CONTROL_MUTATE_INTENTS, REORG_SYNC_INTENTS

    for sub in dispatch_decisions:
        if sub.worker != "job_control" or sub.intent not in JOB_CONTROL_MUTATE_INTENTS:
            continue
        result = job_control_worker(
            ctx,
            effective_text,
            dispatch_snapshot(turn_context, supervisor_decision=sub.model_dump()),
        )
        job_control_results.append(result)
        if result.get("job_action"):
            last_job_control = result

    for sub in dispatch_decisions:
        if sub.worker != "reorg" or sub.intent not in REORG_SYNC_INTENTS or not sub.dispatch:
            continue
        from app.agents.workers.reorg import reorg_worker

        result = reorg_worker(
            ctx,
            effective_text,
            dispatch_snapshot(turn_context, supervisor_decision=sub.model_dump(), turn_id=turn_id),
        )
        reorg_sync_results.append(result)
        if result.get("graph_write"):
            sync_graph_write = True
            sync_dispatched_worker = "reorg"
        if turn_id and thread_id:
            append_turn_effect(
                thread_id,
                turn_id=turn_id,
                kind="reorg_sync",
                forward={"worker": "reorg", "intent": sub.intent},
                inverse={},
            )

    background_decisions = [
        sub
        for sub in dispatch_decisions
        if sub.worker != "job_control"
        and not (sub.worker == "reorg" and sub.intent in REORG_SYNC_INTENTS)
        and not (sub.worker == "conversation" and sub.intent == "conversation")
        and needs_foreground_dispatch(sub, scope_blocked=scope_blocked)
    ]
    conversation_only = (
        all(
            sub.worker == "conversation"
            and not needs_foreground_dispatch(sub, scope_blocked=scope_blocked)
            for sub in dispatch_decisions
        )
        and not background_decisions
    )

    work_queue: list[dict[str, Any]] = []
    same_turn_jobs: list[dict[str, Any]] = []
    dispatch_pending = False
    already_running = False

    for sub in background_decisions:
        sub_kind = sub.worker
        sub_dispatch = needs_foreground_dispatch(sub, scope_blocked=scope_blocked)
        if sub_dispatch and sub_kind in {"gist", "intradoc"}:
            from app.agents.routing.referenced_nodes import referenced_node_row_map

            row_map = referenced_node_row_map(store, project_id, turn_context)
            selected_roots = [
                node_id
                for node_id in turn_context.get("selected_node_ids") or []
                if row_map.get(str(node_id), {}).get("node_kind") == "ROOT"
            ]
            source = resolve_source_reference(
                effective_text,
                fields,
                selected_reference=sub.source_reference,
                selected_field=sub.source_field,
            )
            existing_source_root = next(
                (
                    node.id
                    for node in store.list_nodes(project_id)
                    if source.url
                    and node.node_kind.value == "ROOT"
                    and node.source_uri == source.url
                ),
                None,
            )
            record_routing_source(
                thread_id,
                worker=sub_kind,
                source_url=source.url,
                title=sub.title or fields.get("title"),
                root_id=(
                    (selected_roots[0] if len(selected_roots) == 1 else None)
                    or existing_source_root
                ),
                turn_id=turn_id,
            )
        jobs_snapshot = job_runtime.list_jobs(thread_id)
        jobs_merged = list(jobs_snapshot) + same_turn_jobs
        plan = resolve_job_dispatch(
            store=store,
            thread_id=thread_id,
            project_id=project_id,
            worker_kind=sub_kind,
            effective_text=effective_text,
            context_json=dispatch_snapshot(turn_context, supervisor_decision=sub.model_dump()),
            jobs=jobs_snapshot,
            pending_approvals=store.list_pending(project_id, thread_id),
            introduction=project.introduction or "",
            dispatch_allowed=sub_dispatch,
        )
        fallback_blocker = (
            str(plan.job_id) if plan.reason == "already_running" and plan.job_id else None
        )
        blocked_by = resolve_chain_blockers(
            sub,
            jobs_merged,
            same_turn_jobs=same_turn_jobs,
            parent_turn_id=turn_id,
            effective_text=effective_text,
            fallback_job_id=fallback_blocker,
        )
        sub_dump = sub.model_dump()
        if sub_dispatch and should_create_pending_job(sub, blocked_by):
            work_queue.append(
                {
                    "kind": "pending",
                    "decision": sub_dump,
                    "blocked_by": blocked_by,
                    "plan": {
                        "action": plan.action,
                        "job_id": plan.job_id,
                        "approval_id": plan.approval_id,
                        "affinity_key": plan.affinity_key,
                        "reason": plan.reason,
                    },
                }
            )
            dispatch_pending = True
            if plan.reason == "already_running":
                already_running = True
            continue
        fn_name = sub_kind if sub_dispatch and plan.action != "skip" else None
        if sub_dispatch and plan.reason == "already_running":
            already_running = True
            dispatch_pending = True
        elif fn_name:
            dispatch_pending = True
            work_queue.append(
                {
                    "kind": "dispatch",
                    "decision": sub_dump,
                    "plan": {
                        "action": plan.action,
                        "job_id": plan.job_id,
                        "approval_id": plan.approval_id,
                        "affinity_key": plan.affinity_key,
                        "reason": plan.reason,
                    },
                    "worker_kind": sub_kind,
                }
            )

    had_sync_reorg = bool(reorg_sync_results)
    if (
        not dispatch_pending
        and not job_control_results
        and not had_sync_reorg
        and conversation_only
        and plan_incomplete(decision, turn_context)
    ):
        return {
            **state,
            "turn_outcome": "clarify",
            "clarify": _clarify_payload(
                error_code="supervisor_plan_incomplete",
                detail={},
                route="supervisor_plan_incomplete",
            ),
        }

    multi_count = len(background_decisions) if background_decisions else len(dispatch_decisions)
    had_executable = dispatch_pending or bool(job_control_results) or had_sync_reorg
    primary_worker = decision.tasks[0].worker if decision.tasks else "conversation"
    speak_plan = _build_speak_plan(
        decision=decision,
        worker_kind=primary_worker,
        job_control_results=job_control_results,
        dispatch_pending=dispatch_pending,
        background_decisions=background_decisions,
        multi_count=multi_count,
        already_running=already_running,
        briefing_pending_approvals=int(
            (turn_context.get("session_state") or {}).get("pending_approval_count") or 0
        ),
        conversation_only=conversation_only,
        had_executable=had_executable,
    )

    return {
        **state,
        "materialized_decisions": [d.model_dump() for d in dispatch_decisions],
        "work_queue": work_queue,
        "job_control_results": job_control_results,
        "last_job_control": last_job_control,
        "reorg_sync_results": reorg_sync_results,
        "sync_graph_write": sync_graph_write,
        "dispatch_pending": dispatch_pending,
        "already_running": already_running,
        "conversation_only": conversation_only,
        "speak_plan": speak_plan,
        "dispatched_worker": sync_dispatched_worker or state.get("dispatched_worker"),
        "turn_outcome": "dispatched" if (dispatch_pending or had_sync_reorg) else "routed",
    }


def _build_speak_plan(
    *,
    decision: SupervisorPlan,
    worker_kind: str,
    job_control_results: list[dict[str, Any]],
    dispatch_pending: bool,
    background_decisions: list[WorkerRoute],
    multi_count: int,
    already_running: bool,
    briefing_pending_approvals: int,
    conversation_only: bool,
    had_executable: bool,
) -> dict[str, Any]:
    segments: list[dict[str, Any]] = []
    for jc in job_control_results:
        if jc.get("error"):
            continue
        segments.append(
            {
                "intent": UtteranceIntent.JOB_CONTROL_RESULT.value,
                "facts": {
                    "job_action": jc.get("job_action"),
                    "worker": jc.get("worker"),
                    "job_id": jc.get("job_id"),
                    "job_status": jc.get("job_status"),
                },
            }
        )
    if dispatch_pending:
        primary_worker = background_decisions[0].worker if background_decisions else worker_kind
        dispatched_workers = [d.worker for d in background_decisions]
        if multi_count > 1:
            segments.append(
                {
                    "intent": UtteranceIntent.MULTI_DISPATCH_INTERIM.value,
                    "facts": {
                        "job_count": multi_count,
                        "workers": dispatched_workers,
                        "pending_approval_count": briefing_pending_approvals,
                        "require_reorg_confirm": briefing_pending_approvals > 0
                        or "reorg" in dispatched_workers,
                    },
                }
            )
        else:
            segments.append(
                {
                    "intent": UtteranceIntent.DISPATCH_INTERIM.value,
                    "facts": {
                        "worker_kind": primary_worker,
                        "already_running": already_running,
                        "pending_approval_count": briefing_pending_approvals,
                        "require_reorg_confirm": briefing_pending_approvals > 0
                        or primary_worker == "reorg",
                    },
                }
            )
    mode = "segments"
    if had_executable and segments:
        mode = "segments"
    elif not had_executable:
        from app.agents.routing.supervisor_prep import plan_status_intent

        if plan_status_intent(decision):
            mode = "job_status"
        elif decision.reply and conversation_only:
            mode = "supervisor_reply"
        else:
            mode = "normal_turn"
    elif had_executable:
        mode = "supervisor_supplement" if segments else "normal_turn"

    return {
        "mode": mode,
        "segments": segments,
        "had_executable": had_executable,
        "conversation_only": conversation_only,
    }


def dispatch_jobs_node(state: TurnState) -> dict[str, Any]:
    """Enqueue pending and background jobs from ``work_queue``."""
    if state.get("clarify"):
        return state

    store = get_store()
    project_id = state["project_id"]
    thread_id = state["thread_id"]
    turn_id = state.get("turn_id") or ""
    turn_context = state["turn_context"]
    effective_text = state.get("effective_text") or state["text"]
    fields = turn_context.get("custom_fields") or {}
    project = store.get_project(project_id)
    work_queue = list(state.get("work_queue") or [])

    if not state.get("dispatch_pending") or not work_queue:
        return {**state, "dispatched_jobs": [], "job_ids": []}

    ctx = ToolContext(project_id=project_id, thread_id=thread_id, store=store)
    job_ids: list[str] = []
    dispatched_worker: str | None = None
    dispatched_jobs: list[dict[str, Any]] = []
    same_turn_jobs: list[dict[str, Any]] = []

    for entry in work_queue:
        kind = entry.get("kind")
        sub_dump = entry.get("decision") or {}
        sub = WorkerRoute.model_validate(sub_dump)
        if kind == "pending":
            blocked_by = list(entry.get("blocked_by") or [])
            plan_info = entry.get("plan") or {}
            merged_jobs = list(job_runtime.list_jobs(thread_id)) + same_turn_jobs
            blocked_by = (
                resolve_chain_blockers(
                    sub,
                    merged_jobs,
                    same_turn_jobs=same_turn_jobs,
                    parent_turn_id=turn_id,
                    effective_text=effective_text,
                    fallback_job_id=(
                        str(plan_info.get("job_id"))
                        if plan_info.get("reason") == "already_running" and plan_info.get("job_id")
                        else None
                    ),
                )
                or blocked_by
            )
            if blocked_by:
                sub_dump = {**sub_dump, "after_job_ids": blocked_by}
            sub_kind = sub.worker
            affinity = affinity_key_for_worker(
                sub_kind,
                store=store,
                project_id=project_id,
                context_json=dispatch_snapshot(turn_context, supervisor_decision=sub_dump),
                introduction=project.introduction or "",
            )
            ctx_json_dispatch = dispatch_snapshot(
                turn_context,
                supervisor_decision=sub_dump,
                turn_id=turn_id,
                foreground_dispatch=True,
            )
            ctx_json_dispatch["custom_fields"] = fields
            created_by = "hold" if sub.defer and not blocked_by else "chain"
            try:
                job = job_runtime.create_pending_job(
                    thread_id=thread_id,
                    project_id=project_id,
                    worker_kind=sub_kind,
                    text=effective_text,
                    dispatch_context=ctx_json_dispatch,
                    blocked_by_job_ids=blocked_by,
                    affinity_key=affinity,
                    chain_meta={"created_by": created_by, "parent_turn_id": turn_id},
                )
            except ValueError:
                continue
            jid = str(job.get("job_id") or "")
            job_ids.append(jid)
            same_turn_jobs.append(job)
            dispatched_worker = dispatched_worker or sub_kind
            dispatched_jobs.append({"job": job, "source": "pending"})
            append_turn_effect(
                thread_id,
                turn_id=turn_id,
                kind="pending_job",
                forward={"job_id": jid, "worker": sub_kind},
                inverse={},
            )
        elif kind == "dispatch":
            sub_kind = str(entry.get("worker_kind") or sub.worker)
            plan_raw = entry.get("plan") or {}
            plan = JobDispatchPlan(
                action=plan_raw.get("action", "create"),
                job_id=plan_raw.get("job_id"),
                approval_id=plan_raw.get("approval_id"),
                affinity_key=str(plan_raw.get("affinity_key") or ""),
                reason=str(plan_raw.get("reason") or ""),
            )
            fn = worker_handler(sub_kind)
            ctx_json_dispatch = dispatch_snapshot(
                turn_context,
                supervisor_decision=sub_dump,
                turn_id=turn_id,
                foreground_dispatch=True,
            )
            job = job_runtime.dispatch_background_worker(
                thread_id=thread_id,
                worker_kind=sub_kind,
                ctx=ctx,
                text=effective_text,
                context=ctx_json_dispatch,
                worker_fn=fn,
                project_id=project_id,
                plan=plan,
            )
            if job:
                jid = str(job.get("job_id") or "")
                job_ids.append(jid)
                same_turn_jobs.append(job)
                dispatched_worker = sub_kind
                dispatched_jobs.append({"job": job, "source": "dispatch"})
                append_turn_effect(
                    thread_id,
                    turn_id=turn_id,
                    kind="job_dispatch",
                    forward={"job_id": jid, "worker": sub_kind},
                    inverse={},
                )

    return {
        **state,
        "job_ids": job_ids,
        "dispatched_worker": dispatched_worker,
        "dispatched_jobs": dispatched_jobs,
        "turn_outcome": "dispatched" if job_ids else state.get("turn_outcome", "routed"),
    }
