"""Single builder for dock-turn routing context (graph load once per turn)."""

from __future__ import annotations

from typing import Any

from app.agents.routing.context_preprocessor import (
    crowded_hubs_for_supervisor,
    graph_candidates_for_supervisor,
    graph_candidates_merged_with_node_ids,
)
from app.agents.routing.routing_payload import needs_full_graph_candidates
from app.agents.session.session_plane import (
    build_routing_hints,
    build_session_briefing,
    merge_persisted_custom_fields,
)
from app.config import settings
from app.db import Store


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
    selected = [str(x) for x in (ctx_json.get("selected_node_ids") or []) if x]
    legacy_query = str((merged_fields or {}).get("query_node_id") or "").strip()
    if legacy_query and legacy_query not in selected:
        selected.append(legacy_query)

    routing_context: dict[str, Any] = {
        **ctx_json,
        "selected_node_ids": selected,
        "custom_fields": merged_fields,
        # High-degree nodes for reorg routing hints (structure only, not utterance matching).
        "reorg_hub_candidates": crowded_hubs_for_supervisor(store, project_id),
        # Bounded checkpoint hints: recent transcript, graph writes, current_source, focus_root.
        "routing_hints": build_routing_hints(thread_id),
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
    # ToDo: To be removed as it will use graph traversal for nodes outside the resolved refs.
    graph_cap = (
        settings.GRAPH_CANDIDATES_CAP_FULL
        if needs_full_graph_candidates(routing_context)
        else settings.GRAPH_CANDIDATES_CAP
    )
    routing_context["graph_candidates"] = list(
        graph_candidates_for_supervisor(store, project_id, limit=graph_cap)
    )
    return routing_context, briefing


def apply_resolved_refs_to_context(
    routing_context: dict[str, Any],
    resolved_refs: dict[str, Any],
    *,
    store: Store,
    project_id: str,
) -> dict[str, Any]:
    """Merge ``resolved_refs`` into routing_context for Supervisor and workers.

    Does not re-resolve names; only attaches ids from ``resolve_graph_references``
    to ``selected_node_ids`` and ``graph_candidates``.
    """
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
    ctx["graph_candidates"] = graph_candidates_merged_with_node_ids(
        store,
        project_id,
        list(ctx.get("graph_candidates") or []),
        [str(nid) for nid in node_ids],
    )
    return ctx
