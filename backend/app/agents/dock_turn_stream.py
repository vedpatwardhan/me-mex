"""SSE entry for LangGraph-backed dock turns."""

from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Any

from app.agents.conversation_turn import astream_conversation_turn


async def astream_dock_turn_graph(
    *,
    project_id: str,
    thread_id: str,
    text: str,
    context_json: dict[str, Any] | None = None,
) -> AsyncIterator[dict[str, Any]]:
    """Stream dock SSE events (LangGraph routing subgraph + materialize/dispatch)."""
    async for chunk in astream_conversation_turn(
        project_id=project_id,
        thread_id=thread_id,
        text=text,
        context_json=context_json,
    ):
        yield chunk
