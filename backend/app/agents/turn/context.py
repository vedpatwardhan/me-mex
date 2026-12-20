"""Single builder for dock-turn routing context (graph load once per turn)."""

from __future__ import annotations

from typing import Any

from app.agents.routing.context_preprocessor import (
    crowded_hubs_for_supervisor,
    graph_candidates_for_supervisor,
)
from app.agents.routing.routing_payload import needs_full_graph_candidates
from app.agents.session.session_plane import (
    build_routing_memory,
    build_session_briefing,
    merge_persisted_custom_fields,
)
from app.config import settings
from app.db import Store
from app.errors import NotFoundError


def build_turn_context(
    *,
    store: Store,
    project_id: str,
    thread_id: str,
    ctx_json: dict[str, Any],
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Assemble ``routing_context`` and session ``briefing`` for one dock turn.

    Args:
        store: Graph store.
        project_id: Active project.
        thread_id: Session thread.
        ctx_json: Raw dock ``context_json`` from the client.

    Returns:
        ``(routing_context, briefing)`` — Supervisor consumes ``routing_context``;
        conversation turn rebuilds ``briefing`` later for speak (often with worker snippets).
    """
    # Session snapshot (jobs, scope phase, reorg approvals): full shape for Convo/dock;
    # only a trimmed subset is copied into routing_context.session_state for Supervisor.
    briefing = build_session_briefing(
        project_id=project_id,
        thread_id=thread_id,
    )
    # Authoritative turn inputs: client custom_fields merged with thread-persisted fields (02 §3).
    merged_fields = merge_persisted_custom_fields(
        thread_id,
        ctx_json.get("custom_fields") if isinstance(ctx_json.get("custom_fields"), dict) else {},
    )
    routing_context: dict[str, Any] = {
        **ctx_json,
        "custom_fields": merged_fields,
        # High-degree nodes for reorg routing hints (structure only, not utterance matching).
        "reorg_hub_candidates": crowded_hubs_for_supervisor(store, project_id),
        # Bounded checkpoint memory: recent transcript, graph writes, current_source, focus_root.
        "routing_memory": build_routing_memory(thread_id),
        # Job/approval facts for Supervisor JSON — not the whole briefing (token discipline).
        "session_state": {
            "active_jobs": [
                {
                    key: job.get(key)
                    for key in ("job_id", "worker", "status", "label")
                    if job.get(key) is not None
                }
                for job in (briefing.get("active_jobs") or [])
            ],
            "pending_approval_count": briefing.get("pending_approval_count") or 0,
            "completed_worker_results": briefing.get("completed_worker_results") or [],
            "recent_jobs": briefing.get("recent_jobs") or [],
            "pending_jobs": briefing.get("pending_jobs") or [],
        },
    }

    # Link/supervisor target menu: 15 default, 80 when the turn needs broader graph context.
    graph_cap = (
        settings.GRAPH_CANDIDATES_CAP_FULL
        if needs_full_graph_candidates(routing_context)
        else settings.GRAPH_CANDIDATES_CAP
    )
    graph_candidates = list(graph_candidates_for_supervisor(store, project_id, limit=graph_cap))
    # Ensure the paper/root the user is discussing is linkable even if outside the cap slice.
    memory = routing_context.get("routing_memory") or {}
    current_source = memory.get("current_source") or {}
    focus_root = memory.get("focus_root") or {}
    focused_id = str(current_source.get("root_id") or focus_root.get("id") or "")
    if focused_id and not any(node.get("id") == focused_id for node in graph_candidates):
        try:
            focused_node = store.get_node(focused_id)
        except NotFoundError:
            focused_node = None
        if focused_node and focused_node.project_id == project_id:
            graph_candidates.append(
                {
                    "id": focused_node.id,
                    "title": focused_node.title[:180],
                    "node_kind": focused_node.node_kind.value,
                }
            )
    routing_context["graph_candidates"] = graph_candidates
    return routing_context, briefing


def apply_resolved_refs_to_context(
    routing_context: dict[str, Any],
    resolved_refs: dict[str, Any],
) -> dict[str, Any]:
    """Merge ``resolved_refs`` into routing_context for Supervisor and workers."""
    ctx = dict(routing_context)
    ctx["resolved_refs"] = resolved_refs
    node_ids = list(resolved_refs.get("node_ids") or [])
    existing = list(ctx.get("selected_node_ids") or [])
    if node_ids or existing:
        ctx["selected_node_ids"] = list(dict.fromkeys([*existing, *node_ids]))
    by_name = resolved_refs.get("by_name") or {}
    if by_name:
        rows = list(ctx.get("resolved_name_rows") or [])
        known = {r.get("name") for r in rows if isinstance(r, dict)}
        for name, nid in by_name.items():
            if name not in known:
                rows.append({"name": name, "node_id": nid})
        ctx["resolved_name_rows"] = rows
    return ctx
