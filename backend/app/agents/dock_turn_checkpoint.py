"""Project dock-turn state into the JSON session checkpoint (short-term write-through)."""

from __future__ import annotations

from typing import Any

from app.agents.session_plane import save_dock_turn_projection


def write_dock_turn_projection(thread_id: str, *, state: dict[str, Any]) -> None:
    """Persist LangGraph dock-turn fields the UI and debugging tools already read.

    Args:
        thread_id: Session thread id.
        state: Partial dock turn state (resolved_refs, supervisor_history, outcome).
    """
    projection = {
        "resolved_refs": state.get("resolved_refs"),
        "supervisor_pass": state.get("supervisor_pass"),
        "supervisor_history": state.get("supervisor_history"),
        "turn_outcome": state.get("turn_outcome"),
    }
    save_dock_turn_projection(
        thread_id,
        {k: v for k, v in projection.items() if v is not None},
    )
