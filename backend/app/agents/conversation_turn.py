"""Dock turn stream: reviewed text in via POST; SSE tokens out; optional async worker dispatch."""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator
from typing import Any

from app.agents import job_runtime
from app.agents.context_preprocessor import (
    crowded_hubs_for_supervisor,
    graph_candidates_for_supervisor,
)
from app.agents.conversation_utterance import (
    UtteranceIntent,
    astream_conversation_utterance,
    astream_dock_conversation_reply,
    build_conversation_turn,
    build_multi_utterance_turn,
    conversation_prompt_inputs,
    segments_coalesce_compatible,
)
from app.agents.dispatch_materializer import materialize_dispatches
from app.agents.job_affinity import affinity_key_for_worker, resolve_job_dispatch
from app.agents.job_chain_resolve import (
    resolve_chain_blockers,
    should_create_pending_job,
)
from app.agents.routing_payload import needs_full_graph_candidates
from app.agents.session_plane import (
    build_routing_memory,
    build_session_briefing,
    merge_persisted_custom_fields,
    persisted_custom_fields_for_checkpoint,
    record_routing_source,
)
from app.agents.source_reference import resolve_source_reference
from app.agents.supervisor_routing_budget import plan_incomplete, should_append_supervisor_reply
from app.agents.turn_dispatch import (
    needs_foreground_dispatch,
    resolve_turn_route_async,
)
from app.agents.turn_journal import (
    append_turn_effect,
    begin_turn_journal,
    commit_turn_journal,
    is_aborted,
    new_turn_id,
    rollback_pending_turn,
    set_pending_user_text,
)
from app.agents.worker_registry import worker_handler
from app.config import settings
from app.db import ToolContext, get_store
from app.errors import NotFoundError
from app.llm.schemas import WorkerRoute

_log = logging.getLogger("memex.v2.conversation_turn")

_OPEN_JOB_STATUSES = frozenset({"running", "paused", "pending", "awaiting_approval"})


def _job_status_utterance_facts(
    decision: Any,
    *,
    thread_id: str,
    briefing: dict[str, Any],
) -> dict[str, Any]:
    """Build utterance facts for a status turn when routing targeted a specific job.

    Resolves the job row from the supervisor ``target_id``, a single open job on
    the thread, or a sole entry in the session briefing's active jobs.

    Args:
        decision: Supervisor routing decision (expects optional ``target_id``).
        thread_id: Conversation thread used to list runtime jobs.
        briefing: Session briefing dict with optional ``active_jobs``.

    Returns:
        A dict of job fields for the conversation model, or
        ``{"status_check_only": True}`` when no job could be resolved.
    """
    jobs = job_runtime.list_jobs(thread_id)
    target_id = str(decision.target_id or "") if getattr(decision, "target_id", None) else ""
    job: dict[str, Any] | None = None
    if target_id:
        job = next((row for row in jobs if str(row.get("job_id")) == target_id), None)
    if not job:
        open_rows = [row for row in jobs if row.get("status") in _OPEN_JOB_STATUSES]
        if len(open_rows) == 1:
            job = open_rows[0]
    if not job:
        active = briefing.get("active_jobs") or []
        if len(active) == 1:
            aid = str(active[0].get("job_id") or "")
            job = next((row for row in jobs if str(row.get("job_id")) == aid), None) or dict(
                active[0]
            )
    if not job:
        return {"status_check_only": True}
    return {
        "job_id": job.get("job_id"),
        "worker": job.get("worker"),
        "job_status": job.get("status"),
        "label": job.get("label"),
        "status_check_only": True,
    }


# Re-export for tests and legacy imports
_conversation_prompt_inputs = conversation_prompt_inputs
_astream_dock_conversation_reply = astream_dock_conversation_reply


async def _stream_utterance(
    *,
    intent: UtteranceIntent,
    user_message: str,
    briefing: dict[str, Any],
    project_scope: str,
    user_fields: dict[str, Any] | None,
    utterance_facts: dict[str, Any],
    tokens: list[str],
) -> AsyncIterator[dict[str, Any]]:
    """Stream token events for a single conversation utterance intent.

    Args:
        intent: Template/intent driving prompt selection.
        user_message: Effective user text for the turn.
        briefing: Session briefing passed into the conversation builder.
        project_scope: Project introduction / scope snippet.
        user_fields: Merged custom field values from the dock context.
        utterance_facts: Intent-specific structured facts for the prompt.
        tokens: Mutable list; each streamed token is appended for reply assembly.

    Yields:
        Dock SSE payloads of the form ``{"type": "token", ...}``.
    """
    inp = build_conversation_turn(
        intent=intent,
        user_message=user_message,
        briefing=briefing,
        project_scope=project_scope,
        user_fields=user_fields,
        utterance_facts=utterance_facts,
    )
    async for piece in astream_conversation_utterance(inp, intent=intent):
        tokens.append(piece)
        yield {"type": "token", "content": piece, "source": "conversation"}


async def astream_conversation_turn(
    *,
    project_id: str,
    thread_id: str,
    text: str,
    context_json: dict[str, Any] | None = None,
) -> AsyncIterator[dict[str, Any]]:
    """Orchestrate a full dock turn: route, materialize, stream reply, enqueue jobs.

    Opens a turn journal, calls the Supervisor for a ``WorkerRoute``, expands
    ``dispatch_tasks`` via the materializer, streams foreground conversation
    tokens, then commits or rolls back the journal on abort.

    Args:
        project_id: Project owning the graph and jobs.
        thread_id: Session thread for checkpoints and job runtime.
        text: Raw user message from the dock POST.
        context_json: Dock context (custom fields, graph selection, session fields).

    Yields:
        Dock stream events: ``turn_meta``, ``token``, ``custom`` (jobs), ``turn_end``,
        or ``turn_aborted``.
    """
    ctx_json = dict(context_json or {})
    turn_id = str(ctx_json.get("turn_id") or new_turn_id())
    begin_turn_journal(thread_id, turn_id)
    set_pending_user_text(thread_id, turn_id, text)
    yield {"type": "turn_meta", "turn_id": turn_id, "text": (text or "")[:8000]}
    _log.info(
        "conversation_stream thread_id=%s project_id=%s text_len=%d",
        thread_id,
        project_id,
        len(text or ""),
    )
    store = get_store()
    project = store.get_project(project_id)
    briefing = build_session_briefing(
        project_id=project_id,
        thread_id=thread_id,
    )
    merged_fields = merge_persisted_custom_fields(
        thread_id,
        ctx_json.get("custom_fields") if isinstance(ctx_json.get("custom_fields"), dict) else {},
    )
    routing_context = {
        **{k: v for k, v in ctx_json.items() if k != "graph_candidates"},
        "custom_fields": merged_fields,
        "reorg_hub_candidates": crowded_hubs_for_supervisor(store, project_id),
        "routing_memory": build_routing_memory(thread_id),
        "session_state": {
            "active_jobs": [
                {
                    key: job.get(key)
                    for key in ("job_id", "worker", "status", "label")
                    if job.get(key) is not None
                }
                for job in (briefing.get("active_jobs") or [])
            ],
            "pending_approval_count": briefing.get("pending_approval_count") or 0,
            "completed_worker_results": briefing.get("completed_worker_results") or [],
            "recent_jobs": briefing.get("recent_jobs") or [],
            "pending_jobs": briefing.get("pending_jobs") or [],
        },
    }
    graph_cap = 80 if needs_full_graph_candidates(routing_context) else 15
    graph_candidates = list(graph_candidates_for_supervisor(store, project_id, limit=graph_cap))
    memory = routing_context.get("routing_memory") or {}
    current_source = memory.get("current_source") or {}
    focus_root = memory.get("focus_root") or {}
    focused_id = str(current_source.get("root_id") or focus_root.get("id") or "")
    if focused_id and not any(node.get("id") == focused_id for node in graph_candidates):
        try:
            focused_node = store.get_node(focused_id)
        except NotFoundError:
            focused_node = None
        if focused_node and focused_node.project_id == project_id:
            graph_candidates.append(
                {
                    "id": focused_node.id,
                    "title": focused_node.title[:180],
                    "node_kind": focused_node.node_kind.value,
                }
            )
    routing_context["graph_candidates"] = graph_candidates

    decision, effective_text, scope_blocked = await resolve_turn_route_async(
        store=store,
        project_id=project_id,
        thread_id=thread_id,
        text=text,
        context_json=routing_context,
    )
    worker_kind = decision.worker
    scope = project.introduction or ""
    user_fields = ctx_json.get("custom_fields") or {}

    async def clarify_and_end(
        *,
        error_code: str,
        detail: dict[str, Any] | None = None,
        route: str,
    ) -> AsyncIterator[dict[str, Any]]:
        """Stream a clarification reply and finalize the turn without dispatch.

        Args:
            error_code: Materializer or routing code passed into utterance facts.
            detail: Optional structured detail for the clarification prompt.
            route: Short route label recorded on ``turn_end.details``.

        Yields:
            Token events, then ``turn_aborted`` or ``turn_end`` with no jobs dispatched.
        """
        tokens: list[str] = []
        async for ev in _stream_utterance(
            intent=UtteranceIntent.CLARIFICATION,
            user_message=effective_text or text,
            briefing=briefing,
            project_scope=scope,
            user_fields=merged_fields,
            utterance_facts={"error_code": error_code, "detail": detail or {}},
            tokens=tokens,
        ):
            yield ev
        if is_aborted(turn_id):
            rollback_pending_turn(thread_id, turn_id)
            yield {"type": "turn_aborted", "turn_id": turn_id}
            return
        reply = "".join(tokens)
        commit_turn_journal(
            thread_id,
            turn_id,
            user_text=effective_text,
            assistant_text=reply,
            persisted_custom_fields=persisted_custom_fields_for_checkpoint(merged_fields),
        )
        yield {
            "type": "turn_end",
            "turn_id": turn_id,
            "reply": reply,
            "graph_write": False,
            "dispatched": False,
            "worker_kind": "conversation",
            "details": {"route": route},
            "jobs": job_runtime.list_open_jobs(thread_id),
        }

    if decision.source_error in {"link_resolution", "supervisor_invoke_failed"}:
        async for ev in clarify_and_end(
            error_code=str(decision.source_error),
            detail={"message": str(decision.content or "")},
            route=(
                "link_clarification"
                if decision.source_error == "link_resolution"
                else "supervisor_invoke_failed"
            ),
        ):
            yield ev
        return

    if decision.intent == "status" and not briefing.get("worker_result_snippet"):
        briefing = build_session_briefing(
            project_id=project_id,
            thread_id=thread_id,
            include_worker_result=True,
        )
    dispatch = needs_foreground_dispatch(
        decision,
        scope_blocked=scope_blocked,
    )
    fields = routing_context.get("custom_fields") or {}
    session_jobs = routing_context.get("session_state") or {}
    expanded = materialize_dispatches(
        decision,
        effective_text=effective_text,
        custom_fields=fields,
        session_jobs=session_jobs,
        dispatch_allowed=dispatch,
        project_id=project_id,
        introduction=project.introduction or "",
    )
    if expanded.clarification:
        clar = expanded.clarification
        detail = dict(clar.detail)
        if clar.code == "supervisor_source_error" and detail.get("message"):
            detail.setdefault("supervisor_message", detail.pop("message"))
        async for ev in clarify_and_end(
            error_code=clar.code,
            detail=detail,
            route="multi_source_clarification",
        ):
            yield ev
        return

    dispatch_decisions: list[WorkerRoute] = []
    from app.agents.turn_dispatch import normalize_link_decision

    jobs_for_chain = list((routing_context.get("session_state") or {}).get("active_jobs") or [])
    jobs_for_chain.extend(job_runtime.list_open_jobs(thread_id))
    for sub in expanded.decisions:
        if sub.worker == "link" and sub.intent == "link":
            sub = normalize_link_decision(sub, routing_context, utterance=effective_text)
            if sub.source_error == "link_resolution":
                async for ev in clarify_and_end(
                    error_code="link_resolution",
                    detail={"message": str(sub.content or "")},
                    route="link_clarification",
                ):
                    yield ev
                return
        dispatch_decisions.append(sub)
    from app.agents.workers import job_control_worker

    job_control_results: list[dict[str, Any]] = []
    last_job_control: dict[str, Any] = {}
    ctx = ToolContext(project_id=project_id, thread_id=thread_id, store=store)
    for sub in dispatch_decisions:
        if sub.worker != "job_control" and sub.intent != "job_control":
            continue
        result = job_control_worker(
            ctx,
            effective_text,
            {
                **routing_context,
                "supervisor_decision": sub.model_dump(),
            },
        )
        job_control_results.append(result)
        if result.get("job_action"):
            last_job_control = result

    background_decisions = [
        sub
        for sub in dispatch_decisions
        if sub.worker != "job_control"
        and sub.intent != "job_control"
        and not (sub.worker == "conversation" and sub.intent in {"status", "conversation"})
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

    multi_count = len(background_decisions) if background_decisions else len(dispatch_decisions)
    work_queue: list[tuple[str, Any, ...]] = []
    same_turn_jobs: list[dict[str, Any]] = []
    dispatch_pending = False
    already_running = False

    for sub in background_decisions:
        sub_kind = sub.worker
        sub_dispatch = needs_foreground_dispatch(sub, scope_blocked=scope_blocked)
        if sub_dispatch and sub_kind in {"gist", "intradoc"}:
            selected_roots = [
                node_id
                for node_id in routing_context.get("selected_node_ids") or []
                if any(
                    node.get("id") == node_id and node.get("node_kind") == "ROOT"
                    for node in routing_context.get("graph_candidates") or []
                )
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
                    fields.get("root_id")
                    or (selected_roots[0] if len(selected_roots) == 1 else None)
                    or existing_source_root
                ),
            )
        jobs_snapshot = job_runtime.list_jobs(thread_id)
        jobs_merged = list(jobs_snapshot) + same_turn_jobs
        plan = resolve_job_dispatch(
            thread_id=thread_id,
            project_id=project_id,
            worker_kind=sub_kind,
            effective_text=effective_text,
            context_json={**routing_context, "supervisor_decision": sub.model_dump()},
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
        if sub_dispatch and should_create_pending_job(sub, blocked_by):
            work_queue.append(("pending", sub, blocked_by, plan))
            dispatch_pending = True
            if plan.reason == "already_running":
                already_running = True
            continue
        fn = worker_handler(sub_kind) if sub_dispatch and plan.action != "skip" else None
        if sub_dispatch and plan.reason == "already_running":
            already_running = True
            dispatch_pending = True
        elif fn:
            dispatch_pending = True
            work_queue.append(("dispatch", sub, plan, fn))

    tokens: list[str] = []
    had_executable = dispatch_pending or bool(job_control_results)
    user_message = effective_text or text

    async def _stream_text_chunks(msg: str) -> AsyncIterator[dict[str, Any]]:
        """Emit pre-written supervisor reply text as fixed-size token chunks.

        Args:
            msg: Full assistant text to chunk for SSE streaming.

        Yields:
            Token payloads; appends each chunk to the outer ``tokens`` list.
        """
        for i in range(0, len(msg), 32):
            piece = msg[i : i + 32]
            tokens.append(piece)
            yield {"type": "token", "content": piece, "source": "conversation"}

    async def _stream_coalesced_foreground(
        segments: list[tuple[UtteranceIntent, dict[str, Any]]],
    ) -> AsyncIterator[dict[str, Any]]:
        """Stream one or more foreground segments, coalescing when intents allow.

        Optionally appends a supervisor supplement segment when executable work
        was dispatched alongside a partial ``dispatch_tasks`` reply.

        Args:
            segments: Ordered ``(intent, utterance_facts)`` pairs to speak.

        Yields:
            Token events until abort or segments are exhausted.
        """
        supplement = should_append_supervisor_reply(decision, had_executable_tasks=True)
        supervisor_context = str(decision.reply) if supplement and decision.reply else None
        if supplement:
            segments = [
                *segments,
                (UtteranceIntent.NORMAL_TURN, {"supervisor_supplement": True}),
            ]
        intents = [s[0] for s in segments]
        if not segments_coalesce_compatible(intents):
            for intent, facts in segments:
                async for ev in _stream_utterance(
                    intent=intent,
                    user_message=user_message,
                    briefing=briefing,
                    project_scope=scope,
                    user_fields=user_fields,
                    utterance_facts=facts,
                    tokens=tokens,
                ):
                    if is_aborted(turn_id):
                        return
                    yield ev
            return

        inp = build_multi_utterance_turn(
            user_message=user_message,
            briefing=briefing,
            project_scope=scope,
            user_fields=user_fields,
            segments=segments,
            supervisor_context=supervisor_context,
        )
        guard_intent = next(
            (
                i
                for i in intents
                if i
                in (
                    UtteranceIntent.DISPATCH_INTERIM,
                    UtteranceIntent.MULTI_DISPATCH_INTERIM,
                )
            ),
            segments[-1][0],
        )
        async for piece in astream_conversation_utterance(inp, intent=guard_intent):
            if is_aborted(turn_id):
                return
            tokens.append(piece)
            yield {"type": "token", "content": piece, "source": "conversation"}

    foreground_segments: list[tuple[UtteranceIntent, dict[str, Any]]] = []
    for jc in job_control_results:
        if jc.get("error"):
            continue
        foreground_segments.append(
            (
                UtteranceIntent.JOB_CONTROL_RESULT,
                {
                    "job_action": jc.get("job_action"),
                    "worker": jc.get("worker"),
                    "job_id": jc.get("job_id"),
                    "job_status": jc.get("job_status"),
                },
            )
        )

    if dispatch_pending:
        primary_worker = background_decisions[0].worker if background_decisions else worker_kind
        pending_approvals = int(briefing.get("pending_approval_count") or 0)
        dispatched_workers = [d.worker for d in background_decisions]
        if multi_count > 1:
            dispatch_intent = UtteranceIntent.MULTI_DISPATCH_INTERIM
            dispatch_facts = {
                "job_count": multi_count,
                "workers": dispatched_workers,
                "pending_approval_count": pending_approvals,
                "require_reorg_confirm": pending_approvals > 0 or "reorg" in dispatched_workers,
            }
        else:
            dispatch_intent = UtteranceIntent.DISPATCH_INTERIM
            dispatch_facts = {
                "worker_kind": primary_worker,
                "already_running": already_running,
                "pending_approval_count": pending_approvals,
                "require_reorg_confirm": pending_approvals > 0 or primary_worker == "reorg",
            }
        foreground_segments.append((dispatch_intent, dispatch_facts))

    if had_executable and foreground_segments:
        async for ev in _stream_coalesced_foreground(foreground_segments):
            if is_aborted(turn_id):
                break
            yield ev
    elif not had_executable:
        if decision.intent == "status":
            status_facts = _job_status_utterance_facts(
                decision,
                thread_id=thread_id,
                briefing=briefing,
            )
            async for ev in _stream_utterance(
                intent=UtteranceIntent.JOB_STATUS,
                user_message=effective_text or text,
                briefing=briefing,
                project_scope=scope,
                user_fields=user_fields,
                utterance_facts=status_facts,
                tokens=tokens,
            ):
                if is_aborted(turn_id):
                    break
                yield ev
        elif (
            decision.reply and conversation_only and not plan_incomplete(decision, routing_context)
        ):
            async for ev in _stream_text_chunks(str(decision.reply)):
                if is_aborted(turn_id):
                    break
                yield ev
        else:
            inp = conversation_prompt_inputs(
                text=text,
                briefing=briefing,
                project_scope=scope,
                user_fields=user_fields,
            )
            async for piece in astream_dock_conversation_reply(inp):
                if is_aborted(turn_id):
                    break
                tokens.append(piece)
                yield {"type": "token", "content": piece, "source": "conversation"}
    elif (
        had_executable
        and should_append_supervisor_reply(decision, had_executable_tasks=True)
        and not foreground_segments
    ):
        async for ev in _stream_coalesced_foreground(
            [(UtteranceIntent.NORMAL_TURN, {"supervisor_supplement": True})]
        ):
            if is_aborted(turn_id):
                break
            yield ev

    reply = "".join(tokens)

    if is_aborted(turn_id):
        rollback_pending_turn(thread_id, turn_id)
        yield {"type": "turn_aborted", "turn_id": turn_id}
        return

    job_ids: list[str] = []
    dispatched_worker: str | None = None
    if dispatch_pending and work_queue:
        ctx = ToolContext(project_id=project_id, thread_id=thread_id, store=store)
        for entry in work_queue:
            if entry[0] == "pending":
                _, sub, blocked_by, _plan = entry
                sub_kind = sub.worker
                merged_jobs = list(job_runtime.list_jobs(thread_id)) + same_turn_jobs
                blocked_by = (
                    resolve_chain_blockers(
                        sub,
                        merged_jobs,
                        same_turn_jobs=same_turn_jobs,
                        parent_turn_id=turn_id,
                        effective_text=effective_text,
                        fallback_job_id=(
                            str(_plan.job_id)
                            if getattr(_plan, "reason", None) == "already_running" and _plan.job_id
                            else None
                        ),
                    )
                    or blocked_by
                )
                sub_dump = sub.model_dump()
                if blocked_by:
                    sub_dump = {**sub_dump, "after_job_ids": blocked_by}
                affinity = affinity_key_for_worker(
                    sub_kind,
                    project_id=project_id,
                    context_json={**routing_context, "supervisor_decision": sub_dump},
                    introduction=project.introduction or "",
                )
                ctx_json_dispatch = {
                    **routing_context,
                    "foreground_dispatch": True,
                    "supervisor_decision": sub_dump,
                    "turn_id": turn_id,
                    "custom_fields": fields,
                }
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
                except ValueError as exc:
                    _log.warning("pending_job_create_failed worker=%s: %s", sub_kind, exc)
                    continue
                jid = str(job.get("job_id") or "")
                job_ids.append(jid)
                same_turn_jobs.append(job)
                dispatched_worker = dispatched_worker or sub_kind
                yield {"type": "custom", "job": job, "source": "pending"}
                append_turn_effect(
                    thread_id,
                    turn_id=turn_id,
                    kind="pending_job",
                    forward={"job_id": jid, "worker": sub_kind},
                    inverse={},
                )
            else:
                _, sub, plan, fn = entry
                ctx_json_dispatch = {
                    **routing_context,
                    "foreground_dispatch": True,
                    "supervisor_decision": sub.model_dump(),
                    "turn_id": turn_id,
                }
                job = job_runtime.dispatch_background_worker(
                    thread_id=thread_id,
                    worker_kind=sub.worker,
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
                    dispatched_worker = sub.worker
                    append_turn_effect(
                        thread_id,
                        turn_id=turn_id,
                        kind="job_dispatch",
                        forward={"job_id": jid, "worker": sub.worker},
                        inverse={},
                    )
                    yield {"type": "custom", "job": job, "source": "dispatch"}
                    _log.info(
                        "foreground_dispatch job_id=%s worker=%s thread_id=%s",
                        jid,
                        sub.worker,
                        thread_id,
                    )

    commit_turn_journal(
        thread_id,
        turn_id,
        user_text=effective_text,
        assistant_text=reply,
        persisted_custom_fields=persisted_custom_fields_for_checkpoint(fields),
    )

    jobs = job_runtime.list_open_jobs(thread_id)
    approval_id = None
    for j in jobs:
        if j.get("status") != "awaiting_approval":
            continue
        aid = j.get("approval_id") or (j.get("output") or {}).get("approval_id")
        if aid:
            approval_id = aid
            break
    details = {
        "worker": "conversation_turn",
        "route": worker_kind,
        "max_tokens_policy": settings.DOCK_STREAM_MAX_TOKENS,
        "turn_id": turn_id,
    }
    if approval_id:
        details["approval_id"] = approval_id
    if last_job_control.get("job_action"):
        details["job_action"] = last_job_control["job_action"]
        if last_job_control.get("job_status"):
            details["job_status"] = last_job_control["job_status"]

    yield {
        "type": "turn_end",
        "reply": reply,
        "turn_id": turn_id,
        "graph_write": False,
        "dispatched": bool(job_ids),
        "worker_kind": dispatched_worker,
        "job_id": job_ids[0] if job_ids else None,
        "job_ids": job_ids,
        "source": "conversation",
        "details": details,
        "jobs": jobs,
    }
