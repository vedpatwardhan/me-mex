"""Conversation worker (no graph writes) — dock stream + sync invoke."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from typing import Any

from app.agents.routing.supervisor_prep import plan_status_intent
from app.agents.turn.conversation_task import (
    conversation_task_from_plan,
    supervisor_brief_from_task,
    utterance_facts_from_turn_state,
)
from app.agents.turn.conversation_utterance import (
    UtteranceIntent,
    astream_conversation_utterance,
    build_conversation_llm_input,
    invoke_conversation_utterance,
)
from app.db import ToolContext
from app.llm.schemas import SupervisorPlan


def _turn_state_from_context(context: dict[str, Any]) -> dict[str, Any]:
    """Dock dispatch context carries the frozen planning ``turn_state`` snapshot."""
    ts = context.get("turn_state")
    if isinstance(ts, dict):
        return ts
    return {
        "supervisor_decision": context.get("supervisor_decision") or {},
        "clarify": context.get("clarify"),
        "work_queue": context.get("work_queue") or [],
        "job_ids": context.get("job_ids") or [],
        "job_control_results": context.get("job_control_results") or [],
        "already_running": context.get("already_running"),
        "turn_context": context,
    }


def _resolve_utterance_intent(
    *,
    turn_state: dict[str, Any],
    briefing: dict[str, Any],
    thread_id: str,
) -> tuple[UtteranceIntent, dict[str, Any]]:
    clarify = turn_state.get("clarify")
    if clarify:
        return UtteranceIntent.CLARIFICATION, {
            "error_code": clarify.get("error_code"),
            "detail": clarify.get("detail") or {},
        }

    decision = SupervisorPlan.model_validate(turn_state.get("supervisor_decision") or {})
    conv_task = conversation_task_from_plan(decision)
    brief = supervisor_brief_from_task(conv_task)
    facts = utterance_facts_from_turn_state(
        turn_state,
        thread_id=thread_id,
        briefing=briefing,
    )
    if plan_status_intent(decision):
        intent = UtteranceIntent.JOB_STATUS
    elif brief:
        intent = UtteranceIntent.SUPERVISOR_BRIEF
    else:
        intent = UtteranceIntent.NORMAL_TURN
    return intent, facts


async def _astream_intent_utterance(
    *,
    intent: UtteranceIntent,
    user_message: str,
    briefing: dict[str, Any],
    project_scope: str,
    user_fields: dict[str, Any] | None,
    utterance_facts: dict[str, Any],
    tokens: list[str],
) -> AsyncIterator[dict[str, Any]]:
    inp = build_conversation_llm_input(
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


async def astream_conversation_worker(
    ctx: ToolContext,
    text: str,
    *,
    context: dict | None = None,
) -> AsyncIterator[dict[str, Any]]:
    """Stream dock conversation tokens from the Supervisor plan (foreground conversation worker)."""
    ctx_payload = dict(context or {})
    turn_state = _turn_state_from_context(ctx_payload)
    briefing = dict(
        ctx_payload.get("session_briefing")
        or (turn_state.get("turn_context") or {}).get("session_briefing")
        or {}
    )
    user_fields = dict(ctx_payload.get("custom_fields") or {})
    user_message = (ctx_payload.get("user_text") or text or "").strip() or text
    proj = ctx.store.get_project(ctx.project_id)
    project_scope = proj.introduction or ""
    thread_id = ctx.thread_id

    intent, utterance_facts = _resolve_utterance_intent(
        turn_state=turn_state,
        briefing=briefing,
        thread_id=thread_id,
    )
    tokens: list[str] = []
    async for ev in _astream_intent_utterance(
        intent=intent,
        user_message=user_message,
        briefing=briefing,
        project_scope=project_scope,
        user_fields=user_fields,
        utterance_facts=utterance_facts,
        tokens=tokens,
    ):
        yield ev


def conversation_worker(
    ctx: ToolContext,
    text: str,
    *,
    context: dict | None = None,
) -> dict:
    """Synchronous conversation worker — same prompts/intents as ``astream_conversation_worker``."""
    ctx_payload = dict(context or {})
    turn_state = _turn_state_from_context(ctx_payload)
    briefing = dict(
        ctx_payload.get("session_briefing")
        or (turn_state.get("turn_context") or {}).get("session_briefing")
        or {}
    )
    user_fields = dict(ctx_payload.get("custom_fields") or {})
    user_message = (ctx_payload.get("user_text") or text or "").strip() or text
    proj = ctx.store.get_project(ctx.project_id)
    project_scope = proj.introduction or ""
    thread_id = ctx.thread_id

    intent, utterance_facts = _resolve_utterance_intent(
        turn_state=turn_state,
        briefing=briefing,
        thread_id=thread_id,
    )
    inp = build_conversation_llm_input(
        intent=intent,
        user_message=user_message,
        briefing=briefing,
        project_scope=project_scope,
        user_fields=user_fields,
        utterance_facts=utterance_facts,
    )
    reply = invoke_conversation_utterance(inp, intent=intent)
    return {"reply": reply, "graph_write": False}


def conversation_worker_reply_sync(
    ctx: ToolContext,
    text: str,
    *,
    context: dict | None = None,
) -> str:
    """Collect streamed worker output (for tests)."""
    tokens: list[str] = []

    async def _collect() -> str:
        async for ev in astream_conversation_worker(ctx, text, context=context):
            if ev.get("type") == "token":
                tokens.append(str(ev.get("content") or ""))
        return "".join(tokens).strip()

    return asyncio.run(_collect())
