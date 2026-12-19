"""Dock turn stream: journal + LangGraph plan/dispatch, then conversation SSE."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncIterator
from typing import Any

from app.agents import job_runtime
from app.agents.conversation_utterance import (
    UtteranceIntent,
    astream_conversation_utterance,
    astream_dock_conversation_reply,
    build_conversation_turn,
    conversation_prompt_inputs,
)
from app.agents.dock_graph import invoke_dock_turn_graph
from app.agents.dock_turn_speak import astream_post_graph_reply
from app.agents.session_plane import (
    build_session_briefing,
    persisted_custom_fields_for_checkpoint,
)
from app.agents.turn_journal import (
    begin_turn_journal,
    commit_turn_journal,
    is_aborted,
    new_turn_id,
    rollback_pending_turn,
    set_pending_user_text,
)
from app.config import settings
from app.db import get_store
from app.llm.schemas import WorkerRoute

_log = logging.getLogger("memex.v2.conversation_turn")

_OPEN_JOB_STATUSES = frozenset({"running", "paused", "pending", "awaiting_approval"})


def _job_status_utterance_facts(
    decision: Any,
    *,
    thread_id: str,
    briefing: dict[str, Any],
) -> dict[str, Any]:
    """Build utterance facts for a status turn when routing targeted a specific job."""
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
    """Stream token events for a single conversation utterance intent."""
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
        invoke_dock_turn_graph,
        text=text,
        context_json=ctx_json,
        project_id=project_id,
        thread_id=thread_id,
        turn_id=turn_id,
    )
    routing_context = dict(turn_state.get("routing_context") or {})
    decision = WorkerRoute.model_validate(turn_state.get("supervisor_decision") or {})
    effective_text = str(turn_state.get("effective_text") or text)
    merged_fields = routing_context.get("custom_fields") or {}
    worker_kind = decision.worker
    scope = project.introduction or ""
    briefing = build_session_briefing(
        project_id=project_id,
        thread_id=thread_id,
        include_worker_result=decision.intent == "status",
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
        routing_context=routing_context,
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
        "dock_graph_outcome": turn_state.get("turn_outcome"),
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
