"""Conversation worker (no graph writes)."""

from __future__ import annotations

from app.agents.turn.conversation_utterance import conversation_prompt_inputs
from app.db import ToolContext
from app.llm import get_chains


def conversation_worker(
    ctx: ToolContext,
    text: str,
    *,
    context: dict | None = None,
) -> dict:
    """Answer in natural language via ``get_chains().conversation``; no graph writes.

    Args:
        ctx: Project/thread store handle.
        text: User utterance.
        context: Optional turn context (``custom_fields`` are separate from dock ``text``).

    Returns:
        Dict with ``reply`` and ``graph_write=False``.
    """
    proj = ctx.store.get_project(ctx.project_id)
    ctx_payload = context or {}
    inp = conversation_prompt_inputs(
        text=text,
        briefing=dict(ctx_payload.get("session_briefing") or {}),
        project_scope=proj.introduction or "",
        user_fields=ctx_payload.get("custom_fields") or {},
    )
    reply = get_chains().conversation.invoke(inp)
    return {"reply": reply, "graph_write": False}
