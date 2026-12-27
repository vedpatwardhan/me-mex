"""Single builder for dock-turn context (one ``TurnContext`` packet per turn)."""

from __future__ import annotations

from typing import Any, TypedDict

from app.agents.routing.context_preprocessor import crowded_hubs_for_supervisor
from app.agents.session.session_plane import (
    build_routing_hints,
    build_session_briefing,
    merge_persisted_custom_fields,
)
from app.agents.turn.state import ResolvedRefs
from app.db import Store


class TurnContext(TypedDict, total=False):
    """Canonical dock-turn routing packet (only copy on ``TurnState.turn_context``)."""

    custom_fields: dict[str, Any]
    selected_node_ids: list[str]
    session_state: dict[str, Any]
    routing_hints: dict[str, Any]
    reorg_hub_candidates: list[dict[str, Any]]
    resolved_refs: ResolvedRefs
    resolved_name_rows: list[dict[str, Any]]
    project_scope_status: str
    planning_contract: dict[str, Any]
    link_target_rows: list[dict[str, str]]
    session_briefing: dict[str, Any]


def build_turn_context(
    *,
    store: Store,
    project_id: str,
    thread_id: str,
    ctx_json: dict[str, Any],
) -> tuple[TurnContext, dict[str, Any]]:
    """Assemble ``turn_context`` and session ``briefing`` for one dock turn.

    Args:
        store: Graph store.
        project_id: Active project.
        thread_id: Session thread.
        ctx_json: Raw dock HTTP ``context_json`` (client seed only; not stored on graph state).

    Returns:
        ``(turn_context, briefing)`` — full briefing also on ``turn_context.session_briefing`` for Conversation.
    """
    # Session snapshot (jobs, scope phase, reorg approvals): full shape for Convo/dock;
    # only a trimmed subset is copied into turn_context.session_state for Supervisor.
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

    turn: TurnContext = {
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
        "session_briefing": briefing,
    }

    return turn, briefing


def merge_resolved_refs_in_place(
    turn: TurnContext,
    resolved_refs: dict[str, Any],
    *,
    store: Store,
    project_id: str,
) -> None:
    """Merge ``resolved_refs`` into ``turn_context`` for Supervisor and workers.

    Does not re-resolve names; only attaches ids from ``resolve_graph_references``
    to ``selected_node_ids`` on the canonical turn packet.
    """
    turn["resolved_refs"] = resolved_refs  # type: ignore[typeddict-item]
    node_ids = list(resolved_refs.get("node_ids") or [])
    existing = list(turn.get("selected_node_ids") or [])
    if node_ids or existing:
        turn["selected_node_ids"] = list(dict.fromkeys([*existing, *node_ids]))
    by_name = resolved_refs.get("by_name") or {}
    if by_name:
        rows = list(turn.get("resolved_name_rows") or [])
        known = {r.get("name") for r in rows if isinstance(r, dict)}
        for name, nid in by_name.items():
            if name not in known:
                rows.append({"name": name, "node_id": nid})
        turn["resolved_name_rows"] = rows
    attach_link_targets_in_place(turn, store=store, project_id=project_id)


def attach_link_targets_in_place(
    turn: TurnContext,
    *,
    store: Store,
    project_id: str,
) -> None:
    """Store-backed link menu rows for ``resolved_refs.node_ids`` (once per resolve pass)."""
    from app.agents.routing.referenced_nodes import (
        link_target_rows_from_referenced,
        referenced_node_row_map,
    )

    resolved = turn.get("resolved_refs") or {}
    resolved_ids = {str(nid) for nid in (resolved.get("node_ids") or [])}
    row_map = referenced_node_row_map(store, project_id, turn)
    turn["link_target_rows"] = link_target_rows_from_referenced(
        row_map, resolved_node_ids=resolved_ids
    )


def dispatch_snapshot(
    turn: TurnContext,
    *,
    supervisor_decision: dict[str, Any] | None = None,
    turn_id: str | None = None,
    foreground_dispatch: bool | None = None,
    user_text: str | None = None,
) -> dict[str, Any]:
    """Ephemeral worker/job dispatch dict; not stored on ``TurnState``.

    Job ledger may persist this snapshot for resume; it is not written back into graph state.
    """
    snap: dict[str, Any] = dict(turn)
    if supervisor_decision is not None:
        snap["supervisor_decision"] = supervisor_decision
    if turn_id is not None:
        snap["turn_id"] = turn_id
    if foreground_dispatch is not None:
        snap["foreground_dispatch"] = foreground_dispatch
    if user_text is not None:
        snap["user_text"] = user_text
    return snap


def dispatch_user_text(context: dict[str, Any]) -> str:
    """Utterance on this dispatch (dock turn text, including custom-field augmentation)."""
    return str(context.get("user_text") or "").strip()
