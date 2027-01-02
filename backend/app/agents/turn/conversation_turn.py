"""Conversation turn stream: journal + LangGraph plan, reply, dispatch, SSE."""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import AsyncIterator
from typing import Any

from app.agents.jobs import job_runtime
from app.agents.session.session_plane import persisted_custom_fields_for_checkpoint
from app.agents.turn.context import dispatch_snapshot
from app.agents.turn.graph import dispatch_tasks, invoke_turn_graph
from app.agents.turn.journal import (
    begin_turn_journal,
    commit_turn_journal,
    is_aborted,
    new_turn_id,
    rollback_pending_turn,
    set_pending_user_text,
)
from app.agents.turn.state import TurnState
from app.agents.turn.turn_routing_meta import final_work_queue_worker, turn_end_route_label
from app.agents.workers.conversation import astream_conversation_worker
from app.config import settings
from app.db import ToolContext, get_store
from app.services.llm_tracer import llm_tracer
from app.services.phase_timing import log_phase
from app.services.routing_turn_logger import log_routing_turn

_log = logging.getLogger("memex.v2.conversation_turn")


async def astream_conversation_turn(
    *,
    project_id: str,
    thread_id: str,
    text: str,
    context_json: dict[str, Any] | None = None,
) -> AsyncIterator[dict[str, Any]]:
    """Yield SSE-shaped dicts for one user message on ``POST /conversation/turn/stream``.

    Order (supervisor-centric orchestration):
    1. Journal + planning graph (Supervisor + materialize + checkpoint projection).
    2. **Overlap:** ``astream_conversation_worker`` (Supervisor conversation task)
       **while** ``dispatch_tasks`` enqueues **all** ``work_queue`` specialist rows.
    3. Emit per-job ``custom`` cards, commit journal, ``turn_end`` metadata for the dock.
    """
    ctx_json = dict(context_json or {})
    turn_id = str(ctx_json.get("turn_id") or new_turn_id())
    llm_tracer.set_turn_context(
        turn_id=turn_id,
        thread_id=thread_id,
        project_id=project_id,
        turn_kind="dock",
    )
    try:
        async for ev in _astream_conversation_turn_body(
            project_id=project_id,
            thread_id=thread_id,
            text=text,
            ctx_json=ctx_json,
            turn_id=turn_id,
        ):
            yield ev
    finally:
        llm_tracer.clear_turn_context()


async def _astream_conversation_turn_body(
    *,
    project_id: str,
    thread_id: str,
    text: str,
    ctx_json: dict[str, Any],
    turn_id: str,
) -> AsyncIterator[dict[str, Any]]:
    # Turn journal: baseline checkpoint so revert/abort can undo partial work this turn.
    begin_turn_journal(thread_id, turn_id)
    set_pending_user_text(thread_id, turn_id, text)
    get_store().get_project(project_id)
    yield {"type": "turn_meta", "turn_id": turn_id, "text": (text or "")[:8000]}
    _log.info(
        "conversation_stream thread_id=%s project_id=%s text_len=%d",
        thread_id,
        project_id,
        len(text or ""),
    )

    # --- Phase 1: planning graph (no Conversation LLM, no worker execution) ---
    # Scope → resolve refs → Supervisor → materialize (``work_queue`` + conversation task on
    # ``supervisor_decision``) → finalize projection. ``session_briefing`` frozen at turn start.
    plan_start = time.perf_counter()
    turn_state = await asyncio.to_thread(
        invoke_turn_graph,
        text=text,
        context_json=ctx_json,
        project_id=project_id,
        thread_id=thread_id,
        turn_id=turn_id,
    )
    log_phase(
        "dock",
        "planning_complete",
        (time.perf_counter() - plan_start) * 1000,
        turn_id=turn_id,
        thread_id=thread_id,
        project_id=project_id,
        user_text_len=len(text or ""),
        turn_outcome=turn_state.get("turn_outcome"),
        clarify=bool(turn_state.get("clarify")),
    )

    turn_context = turn_state.get("turn_context") or {}
    merged_fields = turn_context.get("custom_fields") or {}
    briefing = dict(
        turn_state.get("session_briefing") or turn_context.get("session_briefing") or {}
    )
    tokens: list[str] = []

    # --- Phase 2: conversation worker stream + specialist dispatch (overlapped) ---
    store = get_store()
    worker_ctx = ToolContext(project_id=project_id, thread_id=thread_id, store=store)
    worker_context = dispatch_snapshot(
        turn_context,
        supervisor_decision=turn_state.get("supervisor_decision"),
        turn_id=turn_id,
        user_text=text,
    )
    worker_context["turn_state"] = turn_state
    worker_context["session_briefing"] = briefing

    enqueue_task: asyncio.Task[TurnState] | None = None
    if not turn_state.get("clarify") and not is_aborted(turn_id):
        enqueue_task = asyncio.create_task(
            asyncio.to_thread(dispatch_tasks, turn_state),
        )

    stream_start = time.perf_counter()
    first_token_ms: float | None = None
    async for ev in astream_conversation_worker(worker_ctx, text, context=worker_context):
        if is_aborted(turn_id):
            break
        if ev.get("type") == "token":
            piece = str(ev.get("content") or "")
            tokens.append(piece)
            if first_token_ms is None:
                first_token_ms = (time.perf_counter() - stream_start) * 1000
        yield ev

    if enqueue_task is not None:
        dispatch_start = time.perf_counter()
        turn_state = await enqueue_task
        log_phase(
            "dock",
            "dispatch_wait",
            (time.perf_counter() - dispatch_start) * 1000,
            turn_id=turn_id,
            thread_id=thread_id,
            project_id=project_id,
        )

    log_phase(
        "dock",
        "conversation_stream",
        (time.perf_counter() - stream_start) * 1000,
        turn_id=turn_id,
        thread_id=thread_id,
        project_id=project_id,
        time_to_first_token_ms=first_token_ms,
        reply_chars=len("".join(tokens)),
        token_chunks=len(tokens),
    )

    # --- Phase 3: dock hooks + persistence ---
    # ``custom`` job cards for rows created in phase 2 (not proactive completion copy).
    for row in turn_state.get("dispatched_jobs") or []:
        if is_aborted(turn_id):
            break
        job = row.get("job")
        if job:
            yield {
                "type": "custom",
                "job": job,
                "source": row.get("source") or "background",
            }

    reply = "".join(tokens)
    if is_aborted(turn_id):
        rollback_pending_turn(thread_id, turn_id)
        log_routing_turn(
            turn_state=turn_state,
            project_id=project_id,
            thread_id=thread_id,
            turn_id=turn_id,
            user_text=text,
            turn_kind="dock",
            aborted=True,
            details_route=turn_end_route_label(turn_state),
        )
        yield {"type": "turn_aborted", "turn_id": turn_id}
        return

    job_ids = [str(j) for j in (turn_state.get("job_ids") or [])]
    last_job_control = dict(turn_state.get("last_job_control") or {})
    reorg_inline = list(turn_state.get("reorg_sync_results") or [])
    inline_graph_write = any(r.get("graph_write") for r in reorg_inline)
    inline_dispatched = bool(turn_state.get("job_control_results")) or bool(reorg_inline)

    # Persist transcript + custom_fields; clears pending journal baseline on success.
    commit_turn_journal(
        thread_id,
        turn_id,
        user_text=text,
        assistant_text=reply,
        persisted_custom_fields=persisted_custom_fields_for_checkpoint(merged_fields),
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
        "route": turn_end_route_label(turn_state),
        "max_tokens_policy": settings.DOCK_STREAM_MAX_TOKENS,
        "turn_id": turn_id,
        "turn_graph_outcome": turn_state.get("turn_outcome"),
    }
    if approval_id:
        details["approval_id"] = approval_id
    if last_job_control.get("job_action"):
        details["job_action"] = last_job_control["job_action"]
        if last_job_control.get("job_status"):
            details["job_status"] = last_job_control["job_status"]
    clarify = turn_state.get("clarify")
    if clarify:
        details["route"] = clarify.get("route")

    log_routing_turn(
        turn_state=turn_state,
        project_id=project_id,
        thread_id=thread_id,
        turn_id=turn_id,
        user_text=text,
        turn_kind="dock",
        dispatched=bool(job_ids) or inline_dispatched,
        worker_kind=final_work_queue_worker(turn_state),
        job_ids=job_ids,
        graph_write=inline_graph_write,
        details_route=details.get("route"),
    )

    # Terminal SSE for this HTTP stream; proactive job-complete copy is a separate
    # completion Supervisor turn on session SSE—not duplicated here.
    yield {
        "type": "turn_end",
        "reply": reply,
        "turn_id": turn_id,
        "graph_write": inline_graph_write,
        "dispatched": bool(job_ids) or inline_dispatched,
        "worker_kind": final_work_queue_worker(turn_state),
        "job_id": job_ids[0] if job_ids else None,
        "job_ids": job_ids,
        "source": "conversation",
        "details": details,
        "jobs": jobs,
    }
