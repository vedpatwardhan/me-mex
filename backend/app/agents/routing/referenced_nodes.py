"""Reference-only node ids and store-backed rows for Supervisor / link validation."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from app.agents.turn.context import TurnContext
    from app.db import Store

_LINK_TARGET_KINDS = frozenset({"CONCEPT_M", "INSIGHT", "HUB", "ROOT"})


def referenced_node_ids(turn: TurnContext | dict[str, Any]) -> list[str]:
    """Ordered union of pins, resolve output, and symbol ids (e.g. genesis)."""
    resolved = turn.get("resolved_refs") or {}
    symbols = resolved.get("symbols") or {}
    symbol_ids = [str(v) for v in symbols.values() if v]
    parts: list[str] = []
    for raw in [
        *(turn.get("selected_node_ids") or []),
        *(resolved.get("ui_selected") or []),
        *(resolved.get("node_ids") or []),
        *symbol_ids,
    ]:
        sid = str(raw or "").strip()
        if sid:
            parts.append(sid)
    return list(dict.fromkeys(parts))


def referenced_node_row_map(
    store: Store,
    project_id: str,
    turn: TurnContext | dict[str, Any],
) -> dict[str, dict[str, str]]:
    """Store-backed id → compact row for referenced nodes only."""
    from app.agents.routing.reference_resolution import resolution_candidate_rows

    return resolution_candidate_rows(store, project_id, referenced_node_ids(turn))


def link_validation_candidate_map(
    context: dict[str, Any],
    *,
    store: Store | None = None,
    project_id: str = "",
) -> dict[str, dict[str, Any]]:
    """Row map for link normalize: store lookup, or test fixture ``referenced_nodes``."""
    if store is not None and project_id:
        return referenced_node_row_map(store, project_id, context)
    explicit = context.get("referenced_nodes")
    if isinstance(explicit, list):
        return {str(row["id"]): row for row in explicit if isinstance(row, dict) and row.get("id")}
    return {}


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
