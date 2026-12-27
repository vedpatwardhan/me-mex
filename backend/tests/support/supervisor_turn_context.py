"""Test harness: mirror dock turn graph through ``resolve_references`` before Supervisor."""

from __future__ import annotations

from typing import Any


def apply_graph_reference_resolution(
    store,
    project_id: str,
    thread_id: str,
    turn_context: dict[str, Any],
    utterance: str,
) -> dict[str, Any]:
    """Run ``resolve_graph_references`` + merge, same as ``resolve_references_node``."""
    from app.agents.routing.graph_reference_resolver import resolve_graph_references
    from app.agents.turn.context import merge_resolved_refs_in_place

    resolved = resolve_graph_references(
        store=store,
        project_id=project_id,
        routing_context=turn_context,
        utterance=utterance,
        thread_id=thread_id,
    )
    merge_resolved_refs_in_place(
        turn_context,
        resolved,
        store=store,
        project_id=project_id,
    )
    return turn_context
