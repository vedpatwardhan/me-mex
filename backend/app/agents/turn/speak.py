"""Conversation layer after turn graph planning (not part of the graph)."""

from __future__ import annotations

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
    build_conversation_turn,
)
from app.llm.schemas import SupervisorPlan


async def astream_intent_utterance(
    *,
    intent: UtteranceIntent,
    user_message: str,
    briefing: dict[str, Any],
    project_scope: str,
    user_fields: dict[str, Any] | None,
    utterance_facts: dict[str, Any],
    tokens: list[str],
) -> AsyncIterator[dict[str, Any]]:
    """One utterance intent → conversation LLM stream as token SSE events."""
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


async def astream_conversation_reply(
    *,
    turn_state: dict[str, Any],
    text: str,
    briefing: dict[str, Any],
    project_scope: str,
    user_fields: dict[str, Any],
    turn_context: dict[str, Any],
    thread_id: str,
    tokens: list[str],
) -> AsyncIterator[dict[str, Any]]:
    """Stream assistant text from ``turn_state`` (conversation task brief, clarify, or reorg)."""
    clarify = turn_state.get("clarify")
    decision = SupervisorPlan.model_validate(turn_state.get("supervisor_decision") or {})
    effective_text = str(turn_state.get("effective_text") or text)
    user_message = effective_text or text

    if clarify:
        async for ev in astream_intent_utterance(
            intent=UtteranceIntent.CLARIFICATION,
            user_message=user_message,
            briefing=briefing,
            project_scope=project_scope,
            user_fields=user_fields,
            utterance_facts={
                "error_code": clarify.get("error_code"),
                "detail": clarify.get("detail") or {},
            },
            tokens=tokens,
        ):
            yield ev
        return

    reorg_sync_results = list(turn_state.get("reorg_sync_results") or [])
    if reorg_sync_results:
        scratch_reply = str(reorg_sync_results[-1].get("reply") or "").strip()
        if scratch_reply:
            async for ev in _stream_text_chunks(scratch_reply, tokens=tokens):
                yield ev
            return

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

    async for ev in astream_intent_utterance(
        intent=intent,
        user_message=user_message,
        briefing=briefing,
        project_scope=project_scope,
        user_fields=user_fields,
        utterance_facts=facts,
        tokens=tokens,
    ):
        yield ev


async def _stream_text_chunks(
    msg: str,
    *,
    tokens: list[str],
) -> AsyncIterator[dict[str, Any]]:
    for i in range(0, len(msg), 32):
        piece = msg[i : i + 32]
        tokens.append(piece)
        yield {"type": "token", "content": piece, "source": "conversation"}
