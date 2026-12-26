"""Reference-only node ids and store-backed rows for Supervisor / link validation."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from app.agents.turn.context import TurnContext
    from app.db import Store

_LINK_TARGET_KINDS = frozenset({"CONCEPT_M", "INSIGHT", "HUB", "ROOT"})


def referenced_node_row_map(
    store: Store,
    project_id: str,
    turn: TurnContext | dict[str, Any],
) -> dict[str, dict[str, str]]:
    """Store-backed id → compact row for ``resolved_refs.node_ids`` only."""
    from app.agents.routing.reference_resolution import resolution_candidate_rows

    resolved = turn.get("resolved_refs") or {}
    node_ids = list(resolved.get("node_ids") or [])
    return resolution_candidate_rows(store, project_id, node_ids)


def link_validation_candidate_map(
    context: dict[str, Any],
    *,
    store: Store,
    project_id: str,
) -> dict[str, dict[str, Any]]:
    """Row map for link normalize: store lookup, or snapshot ``referenced_nodes`` rows."""
    explicit = context.get("referenced_nodes")
    if isinstance(explicit, list):
        return {str(row["id"]): row for row in explicit if isinstance(row, dict) and row.get("id")}
    return referenced_node_row_map(store, project_id, context)


def link_target_rows_from_referenced(
    row_map: dict[str, dict[str, Any]],
    *,
    resolved_node_ids: set[str],
) -> list[dict[str, str]]:
    """Compact link destinations from referenced rows (+ resolved ids)."""
    rows: list[dict[str, str]] = []
    for nid, node in row_map.items():
        kind = str(node.get("node_kind") or "")
        if kind not in _LINK_TARGET_KINDS and nid not in resolved_node_ids:
            continue
        if kind in {"CONCEPT_M", "INSIGHT", "HUB"} or nid in resolved_node_ids:
            rows.append(
                {
                    "id": nid,
                    "title": str(node.get("title") or "")[:180],
                    "node_kind": kind,
                }
            )
    return rows
