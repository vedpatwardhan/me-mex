"""Conversation LLM input assembly and dock SSE streaming."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from enum import StrEnum
from typing import Any

from app.agents.routing.source_reference import resolve_source_reference
from app.agents.session.briefing import conversation_briefing_payload
from app.config import settings
from app.prompts import load_prompt
from app.services.llm_gateway import llm_gateway

EMERGENCY_FALLBACK = (
    "Something went wrong generating a reply. Ask me for a status check if you need an update."
)


def conversation_prompt_inputs(
    *,
    text: str,
    briefing: dict[str, Any],
    project_scope: str,
    user_fields: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Build base ``text`` / ``project_scope`` inputs for the Conversation chain or gateway."""
    conversation_briefing = conversation_briefing_payload(briefing)
    briefing_note = json.dumps(conversation_briefing, ensure_ascii=False)[:4000]
    scope = project_scope or ""
    safe_user_fields = {
        str(key): str(value)[:1200]
        for key, value in (user_fields or {}).items()
        if value is not None
        and not (
            (reference := resolve_source_reference("", {str(key): value})).url or reference.error
        )
    }
    augmented = (
        f"[session_briefing]{briefing_note}[/session_briefing]\n"
        f"[user_provided_fields]{json.dumps(safe_user_fields, ensure_ascii=False)}"
        "[/user_provided_fields]\n"
        f"User: {text}\n"
        "Respond naturally as dock Conversation only (no tools, no graph writes)."
    )
    if briefing.get("scope_complete") is False and not (project_scope or "").strip():
        augmented += (
            "\nProject scope is not committed yet. "
            "Include the words scope and sources in your reply and end with a question."
        )
    return {"text": augmented, "project_scope": scope}


def _conversation_openai_messages(inp: dict[str, Any]) -> list[dict[str, Any]]:
    """Convert Conversation chain input to OpenAI-style chat messages for live streaming."""
    system = load_prompt("conversation", project_scope=inp.get("project_scope") or "")
    return [
        {"role": "system", "content": system},
        {"role": "user", "content": inp["text"]},
    ]


def _scope_onboarding_turn(inp: dict[str, Any]) -> bool:
    """Detect P1 scope-onboarding turns that must end with a clarifying question."""
    blob = str(inp.get("text") or "")
    if "utterance_context" in blob:
        return False
    return '"scope_complete": false' in blob or '"scope_complete": false' in blob.replace(" ", "")


async def astream_dock_conversation_reply(inp: dict[str, Any]) -> AsyncIterator[str]:
    """Stream conversation tokens to the dock SSE text stream."""
    messages = _conversation_openai_messages(inp)
    pieces: list[str] = []
    async for piece in llm_gateway.stream_chat_completion(
        messages,
        max_tokens=settings.DOCK_STREAM_MAX_TOKENS,
        enable_reasoning=False,
        caller="Conversation",
    ):
        if not piece:
            continue
        pieces.append(piece)
        yield piece
    if _scope_onboarding_turn(inp):
        reply = "".join(pieces)
        if reply and "?" not in reply:
            suffix = " What would you like to explore first?"
            pieces.append(suffix)
            yield suffix


class UtteranceIntent(StrEnum):
    """Conversation utterance kinds for dock stream and HITL acknowledgement."""

    NORMAL_TURN = "normal_turn"
    CLARIFICATION = "clarification"
    JOB_STATUS = "job_status"
    APPROVAL_ACK = "approval_ack"
    SUPERVISOR_BRIEF = "supervisor_brief"


def strip_source_fields_for_intent(
    intent: UtteranceIntent,
    user_fields: dict[str, Any] | None,
) -> dict[str, Any]:
    """Drop source-like custom fields for clarify and supervisor brief turns."""
    if intent in {UtteranceIntent.CLARIFICATION, UtteranceIntent.SUPERVISOR_BRIEF}:
        return {}
    return user_fields or {}


def build_conversation_llm_input(
    *,
    intent: UtteranceIntent,
    user_message: str,
    briefing: dict[str, Any],
    project_scope: str,
    user_fields: dict[str, Any] | None = None,
    utterance_facts: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Assemble Conversation LLM input (briefing + utterance_context + user text)."""
    safe_fields = strip_source_fields_for_intent(intent, user_fields)
    facts = utterance_facts or {}
    base = conversation_prompt_inputs(
        text=user_message,
        briefing=briefing,
        project_scope=project_scope,
        user_fields=safe_fields,
    )
    meta = json.dumps(
        {"utterance_intent": intent.value, "utterance_facts": facts},
        ensure_ascii=False,
    )[:2000]
    base["text"] = f"[utterance_context]{meta}[/utterance_context]\n{base['text']}"
    return base


async def astream_conversation_utterance(
    inp: dict[str, Any],
    *,
    intent: UtteranceIntent,
) -> AsyncIterator[str]:
    """Stream a Conversation reply via the dock gateway."""
    _ = intent
    async for piece in astream_dock_conversation_reply(inp):
        yield piece


def invoke_conversation_utterance(
    inp: dict[str, Any],
    *,
    intent: UtteranceIntent,
    max_tokens: int | None = None,
) -> str:
    """Synchronous Conversation invoke (reorg approval acknowledgement)."""
    _ = intent
    messages = _conversation_openai_messages(inp)
    budget = max_tokens or settings.DOCK_STREAM_MAX_TOKENS
    reply = llm_gateway.generate_chat_completion(
        messages,
        max_tokens=budget,
        enable_reasoning=False,
        caller="Conversation",
    )
    text = str(reply or "").strip()
    return text or EMERGENCY_FALLBACK
