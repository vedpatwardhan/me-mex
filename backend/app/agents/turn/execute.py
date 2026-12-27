"""Post-Supervisor turn execution: materialize plans and enqueue jobs."""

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
from app.agents.routing.dispatch_materializer import (
    ClarificationDetail,
    build_turn_clarify,
    materialize_dispatches,
)
from app.agents.routing.source_reference import resolve_source_reference
from app.agents.routing.supervisor_prep import plan_incomplete
from app.agents.routing.turn_dispatch import needs_foreground_dispatch
from app.agents.session.session_plane import record_routing_source
from app.agents.turn.context import dispatch_snapshot
from app.agents.turn.journal import append_turn_effect
from app.agents.turn.state import TurnState
from app.db import ToolContext, get_store
from app.llm.schemas import (
    JOB_CONTROL_MUTATE_INTENTS,
    REORG_SYNC_INTENTS,
    SupervisorPlan,
    WorkerRoute,
)


def _clarify_turn_state(
    state: TurnState,
    clar: ClarificationDetail,
) -> dict[str, Any]:
    return {**state, "turn_outcome": "clarify", "clarify": build_turn_clarify(clar)}


def _sync_dispatch_route(route: WorkerRoute) -> bool:
    """Job control mutations and reorg preview (``propose_reorg``) run inline in dispatch."""
    if route.worker == "job_control" and route.intent in JOB_CONTROL_MUTATE_INTENTS:
        return True
    return bool(route.worker == "reorg" and route.intent in REORG_SYNC_INTENTS and route.dispatch)


def materialize_turn_dispatches(state: TurnState) -> dict[str, Any]:
    """Turn graph node: validate Supervisor plan and build ``work_queue`` only.

    No worker handlers run here — every dispatched task is executed in ``dispatch_tasks``.
    Conversation reply text comes from the Supervisor ``conversation`` task row; ``speak`` reads
    that plan, not jobs created in this node.
    """
    # --- Inputs from prior graph nodes (scope, resolve, supervisor) ---
    store = get_store()
    project_id = state["project_id"]
    thread_id = state["thread_id"]
    turn_id = state.get("turn_id") or ""
    turn_context = state["turn_context"]
    decision = SupervisorPlan.model_validate(state.get("supervisor_decision") or {})
    effective_text = state.get("effective_text") or state["text"]
    project = store.get_project(project_id)

    # --- Phase 1: fail-closed validation → one WorkerRoute per tasks[] row ---
    # materialize_dispatches does not repair plans; it clarifies on bad shape (sources,
    # conversation row, chains, job ids, etc.).
    fields = turn_context.get("custom_fields") or {}
    session_jobs = turn_context.get("session_state") or {}
    expanded = materialize_dispatches(
        plan=decision,
        effective_text=effective_text,
        custom_fields=fields,
        session_jobs=session_jobs,
        routing_context=turn_context,
    )
    if expanded.clarification:
        return _clarify_turn_state(state, expanded.clarification)

    dispatch_decisions: list[WorkerRoute] = list(expanded.decisions)

    # --- Phase 2: who actually gets a work_queue row? ---
    # The mandatory conversation row is kept in materialized_decisions for speak; it is not
    # enqueued. Everything else that needs a job (or sync handler) goes through queued_decisions.
    queued_decisions = [
        route
        for route in dispatch_decisions
        if not (route.worker == "conversation" and route.intent == "conversation")
        and needs_foreground_dispatch(route)
    ]
    conversation_only = (
        all(
            route.worker == "conversation" and not needs_foreground_dispatch(route)
            for route in dispatch_decisions
        )
        and not queued_decisions
    )

    # work_queue entries are executed in dispatch_turn_jobs (background job or sync worker).
    # same_turn_jobs is updated in dispatch_turn_jobs; here we only pass the snapshot for
    # blocker resolution within this planning pass.
    work_queue: list[dict[str, Any]] = []
    same_turn_jobs: list[dict[str, Any]] = []
    dispatch_pending = False
    already_running = False

    # --- Phase 3: per specialist row — affinity, blockers, pending vs dispatch ---
    # Every row here already has dispatch=true (see queued_decisions filter).
    for route in queued_decisions:
        worker_kind = route.worker

        # Stash gist/intradoc source metadata on the thread for dock UI and follow-up turns.
        if worker_kind in {"gist", "intradoc"}:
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
                selected_reference=route.source_reference,
                selected_field=route.source_field,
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
                worker=worker_kind,
                source_url=source.url,
                title=route.title or fields.get("title"),
                root_id=(
                    (selected_roots[0] if len(selected_roots) == 1 else None)
                    or existing_source_root
                ),
                turn_id=turn_id,
            )

        jobs_snapshot = job_runtime.list_jobs(thread_id)
        jobs_merged = list(jobs_snapshot) + same_turn_jobs

        # Dedup / affinity: skip duplicate ingest, attach to already_running job, etc.
        plan = resolve_job_dispatch(
            store=store,
            project_id=project_id,
            worker_kind=worker_kind,
            context_json=dispatch_snapshot(turn_context, supervisor_decision=route.model_dump()),
            jobs=jobs_snapshot,
            pending_approvals=store.list_pending(project_id, thread_id),
            introduction=project.introduction or "",
        )
        fallback_blocker = (
            str(plan.job_id) if plan.reason == "already_running" and plan.job_id else None
        )
        # defer / after_job_ids / after_affinity_keys from Supervisor → concrete job ids.
        blocked_by = resolve_chain_blockers(
            route,
            jobs_merged,
            same_turn_jobs=same_turn_jobs,
            parent_turn_id=turn_id,
            effective_text=effective_text,
            fallback_job_id=fallback_blocker,
        )
        route_dump = route.model_dump()

        # Deferred work: create a pending job row; dispatch_turn_jobs will enqueue when unblocked.
        if should_create_pending_job(route, blocked_by):
            work_queue.append(
                {
                    "kind": "pending",
                    "decision": route_dump,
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

        fn_name = worker_kind if plan.action != "skip" else None
        if plan.reason == "already_running":
            # Same ingest already running — turn still "dispatched" for SSE; no second job.
            already_running = True
            dispatch_pending = True
        elif fn_name:
            dispatch_pending = True
            entry: dict[str, Any] = {
                "kind": "dispatch",
                "decision": route_dump,
                "plan": {
                    "action": plan.action,
                    "job_id": plan.job_id,
                    "approval_id": plan.approval_id,
                    "affinity_key": plan.affinity_key,
                    "reason": plan.reason,
                },
                "worker_kind": worker_kind,
            }
            # job_control mutations and propose_reorg preview run inline in dispatch_turn_jobs.
            if _sync_dispatch_route(route):
                entry["execution"] = "sync"
            work_queue.append(entry)

    # Conversation-only but hints/fields implied more work → clarify (no silent drop).
    if not dispatch_pending and conversation_only and plan_incomplete(decision, turn_context):
        return _clarify_turn_state(
            state,
            ClarificationDetail(code="supervisor_plan_incomplete"),
        )

    return {
        **state,
        "materialized_decisions": [d.model_dump() for d in dispatch_decisions],
        "work_queue": work_queue,
        "job_control_results": [],
        "last_job_control": {},
        "reorg_sync_results": [],
        "sync_graph_write": False,
        "dispatch_pending": dispatch_pending,
        "already_running": already_running,
        "conversation_only": conversation_only,
        "dispatched_worker": state.get("dispatched_worker"),
        # routed = speak-only turn; dispatched = dispatch_turn_jobs has work (incl. pending).
        "turn_outcome": "dispatched" if dispatch_pending else "routed",
    }


def _run_sync_dispatch(
    *,
    ctx: ToolContext,
    effective_text: str,
    turn_context: dict[str, Any],
    turn_id: str,
    route: WorkerRoute,
    route_dump: dict[str, Any],
) -> dict[str, Any]:
    if route.worker == "job_control":
        from app.agents.workers import job_control_worker

        return job_control_worker(
            ctx,
            effective_text,
            dispatch_snapshot(turn_context, supervisor_decision=route_dump),
        )
    from app.agents.workers.reorg import reorg_worker

    return reorg_worker(
        ctx,
        effective_text,
        dispatch_snapshot(turn_context, supervisor_decision=route_dump, turn_id=turn_id),
    )


def dispatch_turn_jobs(state: TurnState) -> dict[str, Any]:
    """Turn graph node: run whatever ``materialize_turn_dispatches`` put on ``work_queue``.

    Speak/conversation already happened from the plan; this node only creates jobs and runs
    workers. Rows are either ``pending`` (blocked or deferred ingest), ``dispatch`` with
    ``execution=sync`` (job_control / ``propose_reorg``), or ``dispatch`` background (gist, link, …).
    """
    if state.get("clarify"):
        return state

    # --- Inputs from materialize (work_queue is the sole execution list) ---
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
    # Jobs created in this pass — merged with store for later rows' blocker resolution.
    same_turn_jobs: list[dict[str, Any]] = []
    job_control_results: list[dict[str, Any]] = list(state.get("job_control_results") or [])
    last_job_control: dict[str, Any] = dict(state.get("last_job_control") or {})
    reorg_sync_results: list[dict[str, Any]] = list(state.get("reorg_sync_results") or [])
    sync_graph_write = bool(state.get("sync_graph_write"))

    for entry in work_queue:
        kind = entry.get("kind")
        route_dump = entry.get("decision") or {}
        route = WorkerRoute.model_validate(route_dump)
        # Sync path: no job row — handler runs inline and updates turn aggregates below.
        if kind == "dispatch" and entry.get("execution") == "sync":
            result = _run_sync_dispatch(
                ctx=ctx,
                effective_text=effective_text,
                turn_context=turn_context,
                turn_id=turn_id,
                route=route,
                route_dump=route_dump,
            )
            if route.worker == "job_control":
                job_control_results.append(result)
                if result.get("job_action"):
                    last_job_control = result
            else:
                reorg_sync_results.append(result)
                if result.get("graph_write"):
                    sync_graph_write = True
                    dispatched_worker = "reorg"
                if turn_id and thread_id:
                    append_turn_effect(
                        thread_id,
                        turn_id=turn_id,
                        kind="reorg_sync",
                        forward={"worker": "reorg", "intent": route.intent},
                        inverse={},
                    )
            continue
        if kind == "pending":
            # Deferred or blocked specialist: pending job until after_job_ids / affinity clear.
            blocked_by = list(entry.get("blocked_by") or [])
            plan_info = entry.get("plan") or {}
            merged_jobs = list(job_runtime.list_jobs(thread_id)) + same_turn_jobs
            blocked_by = (
                resolve_chain_blockers(
                    route,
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
                route_dump = {**route_dump, "after_job_ids": blocked_by}
            worker_kind = route.worker
            affinity = affinity_key_for_worker(
                worker_kind,
                store=store,
                project_id=project_id,
                context_json=dispatch_snapshot(turn_context, supervisor_decision=route_dump),
                introduction=project.introduction or "",
            )
            ctx_json_dispatch = dispatch_snapshot(
                turn_context,
                supervisor_decision=route_dump,
                turn_id=turn_id,
                foreground_dispatch=True,
            )
            ctx_json_dispatch["custom_fields"] = fields
            created_by = "hold" if route.defer and not blocked_by else "chain"
            try:
                job = job_runtime.create_pending_job(
                    thread_id=thread_id,
                    project_id=project_id,
                    worker_kind=worker_kind,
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
            dispatched_worker = dispatched_worker or worker_kind
            dispatched_jobs.append({"job": job, "source": "pending"})
            append_turn_effect(
                thread_id,
                turn_id=turn_id,
                kind="pending_job",
                forward={"job_id": jid, "worker": worker_kind},
                inverse={},
            )
        elif kind == "dispatch":
            # Background worker: affinity plan from materialize → create or update open job.
            worker_kind = str(entry.get("worker_kind") or route.worker)
            plan_raw = entry.get("plan") or {}
            plan = JobDispatchPlan(
                action=plan_raw.get("action", "create"),
                job_id=plan_raw.get("job_id"),
                approval_id=plan_raw.get("approval_id"),
                affinity_key=str(plan_raw.get("affinity_key") or ""),
                reason=str(plan_raw.get("reason") or ""),
            )
            fn = worker_handler(worker_kind)
            ctx_json_dispatch = dispatch_snapshot(
                turn_context,
                supervisor_decision=route_dump,
                turn_id=turn_id,
                foreground_dispatch=True,
            )
            job = job_runtime.dispatch_background_worker(
                thread_id=thread_id,
                worker_kind=worker_kind,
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
                dispatched_worker = worker_kind
                dispatched_jobs.append({"job": job, "source": "dispatch"})
                append_turn_effect(
                    thread_id,
                    turn_id=turn_id,
                    kind="job_dispatch",
                    forward={"job_id": jid, "worker": worker_kind},
                    inverse={},
                )

    return {
        **state,
        "job_ids": job_ids,
        "dispatched_worker": dispatched_worker,
        "dispatched_jobs": dispatched_jobs,
        "job_control_results": job_control_results,
        "last_job_control": last_job_control,
        "reorg_sync_results": reorg_sync_results,
        "sync_graph_write": sync_graph_write,
        "turn_outcome": "dispatched"
        if job_ids or job_control_results or reorg_sync_results
        else state.get("turn_outcome", "routed"),
    }
