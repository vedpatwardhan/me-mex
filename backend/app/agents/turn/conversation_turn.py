"""Dock turn stream: journal + LangGraph plan/dispatch, then conversation SSE."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncIterator
from typing import Any

from app.agents.jobs import job_runtime
from app.agents.routing.supervisor_prep import plan_status_intent
from app.agents.session.session_plane import (
    build_session_briefing,
    persisted_custom_fields_for_checkpoint,
)
from app.agents.turn.graph import invoke_turn_graph
from app.agents.turn.journal import (
    begin_turn_journal,
    commit_turn_journal,
    is_aborted,
    new_turn_id,
    rollback_pending_turn,
    set_pending_user_text,
)
from app.agents.turn.speak import astream_post_graph_reply
from app.config import settings
from app.db import get_store
from app.llm.schemas import SupervisorPlan

_log = logging.getLogger("memex.v2.conversation_turn")


async def astream_conversation_turn(
    *,
    project_id: str,
    thread_id: str,
    text: str,
    context_json: dict[str, Any] | None = None,
) -> AsyncIterator[dict[str, Any]]:
    """Run dock LangGraph (plan + dispatch), then stream one conversation reply."""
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
    project = get_store().get_project(project_id)
    turn_state = await asyncio.to_thread(
        invoke_turn_graph,
        text=text,
        context_json=ctx_json,
        project_id=project_id,
        thread_id=thread_id,
        turn_id=turn_id,
    )
    turn_context = turn_state.get("turn_context") or {}
    decision = SupervisorPlan.model_validate(turn_state.get("supervisor_decision") or {})
    effective_text = str(turn_state.get("effective_text") or text)
    merged_fields = turn_context.get("custom_fields") or {}
    worker_kind = decision.tasks[0].worker if decision.tasks else "conversation"
    scope = project.introduction or ""
    briefing = build_session_briefing(
        project_id=project_id,
        thread_id=thread_id,
        include_worker_result=plan_status_intent(decision),
    )

    for row in turn_state.get("dispatched_jobs") or []:
        if is_aborted(turn_id):
            break
        job = row.get("job")
        if job:
            yield {
                "type": "custom",
                "job": job,
                "source": row.get("source") or "dispatch",
            }

    tokens: list[str] = []
    async for ev in astream_post_graph_reply(
        turn_state=turn_state,
        text=text,
        briefing=briefing,
        project_scope=scope,
        user_fields=merged_fields,
        turn_context=turn_context,
        thread_id=thread_id,
        tokens=tokens,
    ):
        if is_aborted(turn_id):
            break
        yield ev

    reply = "".join(tokens)
    if is_aborted(turn_id):
        rollback_pending_turn(thread_id, turn_id)
        yield {"type": "turn_aborted", "turn_id": turn_id}
        return

    job_ids = [str(j) for j in (turn_state.get("job_ids") or [])]
    dispatched_worker = turn_state.get("dispatched_worker")
    last_job_control = dict(turn_state.get("last_job_control") or {})
    commit_turn_journal(
        thread_id,
        turn_id,
        user_text=effective_text,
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
        "route": worker_kind,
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

    yield {
        "type": "turn_end",
        "reply": reply,
        "turn_id": turn_id,
        "graph_write": bool(turn_state.get("sync_graph_write")),
        "dispatched": bool(job_ids) or bool(turn_state.get("sync_graph_write")),
        "worker_kind": dispatched_worker,
        "job_id": job_ids[0] if job_ids else None,
        "job_ids": job_ids,
        "source": "conversation",
        "details": details,
        "jobs": jobs,
    }
