"""Conversation worker (no graph writes)."""

from __future__ import annotations

from app.db import ToolContext
from app.llm import get_chains


def conversation_worker(
    ctx: ToolContext,
    text: str,
    *,
    context: dict | None = None,
    gist_draft: str | None = None,
) -> dict:
    """Answer in natural language via ``get_chains().conversation``; no graph writes.

    Args:
        ctx: Project/thread store handle.
        text: User utterance.
        context: Optional turn context (``custom_fields`` are separate from dock ``text``).
        gist_draft: When set, return this text directly (supervisor-supplied gist preview).

    Returns:
        Dict with ``reply`` and ``graph_write=False``.
    """
    if gist_draft:
        return {"reply": gist_draft, "graph_write": False}
    proj = ctx.store.get_project(ctx.project_id)
    reply = get_chains().conversation.invoke(
        {"text": text, "project_scope": proj.introduction or ""}
    )
    return {"reply": reply, "graph_write": False}
