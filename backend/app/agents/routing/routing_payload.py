"""Slim Supervisor routing payload (dock turn path)."""

from __future__ import annotations

from typing import Any

from app.config import settings


def needs_full_graph_candidates(context: dict[str, Any] | None) -> bool:
    """Whether Supervisor routing should load a larger ``graph_candidates`` cap.

    Args:
        context: Dock routing context with custom fields and selection.

    Returns:
        True when ROOT is pinned or nodes are selected (needs broader graph slice).
    """
    ctx = context or {}
    fields = ctx.get("custom_fields") or {}
    if fields.get("root_id") or ctx.get("pinned_root_id"):
        return True
    return bool(ctx.get("selected_node_ids"))


def slim_routing_context(context: dict[str, Any]) -> dict[str, Any]:
    """Drop bulky copies from Supervisor human message while keeping routing essentials.

    Args:
        context: Full routing context built for a dock turn.

    Returns:
        Subset with trimmed session, memory, and graph fields for the LLM payload.
    """
    session = context.get("session_state") or {}
    slim_session = {
        "active_jobs": session.get("active_jobs") or [],
        "pending_jobs": session.get("pending_jobs") or [],
        "recent_jobs": session.get("recent_jobs") or [],
        "pending_approval_count": session.get("pending_approval_count") or 0,
        "completed_worker_results": session.get("completed_worker_results") or [],
    }
    memory = context.get("routing_memory") or {}
    slim_memory = {
        "summary": (memory.get("summary") or "")[:800],
        "recent_turns": (memory.get("recent_turns") or [])[-settings.ROUTING_MEMORY_RECENT_TURNS :],
        "focus_root": memory.get("focus_root"),
        "current_source": memory.get("current_source"),
    }
    return {
        "custom_fields": context.get("custom_fields") or {},
        "selected_node_ids": context.get("selected_node_ids") or [],
        "graph_candidates": context.get("graph_candidates") or [],
        "routing_memory": slim_memory,
        "session_state": slim_session,
        "project_scope_status": context.get("project_scope_status"),
        "scope_approval_pending": context.get("scope_approval_pending"),
        "pinned_root_id": context.get("pinned_root_id"),
        "planning_contract": context.get("planning_contract"),
        "reorg_hub_candidates": context.get("reorg_hub_candidates") or [],
    }


def build_structure_session_context(
    worker_context: dict[str, Any],
    *,
    current_utterance: str,
    project_id: str,
    thread_id: str,
) -> dict[str, Any]:
    """Bounded session payload for ingest section selection (required, never empty).

    Args:
        worker_context: Worker or supervisor context with optional memory/session.
        current_utterance: User text for this ingest pass.
        project_id: Project for briefing scope snippet.
        thread_id: Thread for routing memory when not embedded in context.

    Returns:
        Compact dict with utterance, memory, jobs, and scope snippet.
    """
    from app.agents.session.session_plane import build_routing_memory, build_session_briefing

    memory = worker_context.get("routing_memory")
    if not memory:
        memory = build_routing_memory(thread_id)

    session = worker_context.get("session_state") or {}
    slim_session = {
        "active_jobs": session.get("active_jobs") or [],
        "pending_jobs": session.get("pending_jobs") or [],
        "recent_jobs": session.get("recent_jobs") or [],
        "pending_approval_count": session.get("pending_approval_count") or 0,
        "completed_worker_results": session.get("completed_worker_results") or [],
    }
    slim_memory = {
        "summary": (memory.get("summary") or "")[:800],
        "recent_turns": (memory.get("recent_turns") or [])[-settings.ROUTING_MEMORY_RECENT_TURNS :],
        "focus_root": memory.get("focus_root"),
        "current_source": memory.get("current_source"),
    }
    briefing = build_session_briefing(project_id=project_id, thread_id=thread_id)
    scope_snippet = (briefing.get("project_scope_snippet") or "")[:1200]
    return {
        "current_utterance": (current_utterance or "")[:2000],
        "routing_memory": slim_memory,
        "session_state": slim_session,
        "project_scope_snippet": scope_snippet,
        "purpose_hint": worker_context.get("supervisor_decision", {}).get("intent"),
    }
