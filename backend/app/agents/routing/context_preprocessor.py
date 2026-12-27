"""Deterministic turn prep helpers (custom_fields).

``apply_custom_fields_to_text`` runs once per dock turn in ``invoke_turn_graph``. The canonical
packet is ``TurnState.turn_context``; ``resolve_turn_route`` receives that object by reference.
"""

from __future__ import annotations

from typing import Any


def apply_custom_fields_to_text(text: str, context_json: dict[str, Any] | None) -> str:
    """Append authoritative custom field values when present (02 §3)."""
    if not context_json:
        return text
    fields = context_json.get("custom_fields") or {}
    if not isinstance(fields, dict) or not fields:
        return text
    parts = [text.strip()] if text and text.strip() else []
    for key, value in fields.items():
        if value is None or value == "":
            continue
        parts.append(f"{key}={value}")
    return "\n".join(parts)


def project_scope_complete(introduction: str | None) -> bool:
    return bool((introduction or "").strip())


def graph_candidate_row(node) -> dict[str, str]:
    """One Supervisor link-menu row for a store node."""
    return {
        "id": node.id,
        "title": node.title[:180],
        "node_kind": node.node_kind.value,
    }


def crowded_hubs_for_supervisor(
    store,
    project_id: str,
    *,
    min_degree: int | None = None,
    limit: int = 5,
) -> list[dict[str, int | str]]:
    """High-degree nodes for reorg routing (graph structure only, not utterance matching)."""
    from app.config import settings

    floor = settings.DEGREE_THRESHOLD if min_degree is None else min_degree
    rows: list[dict[str, int | str]] = []
    for node in store.list_nodes(project_id):
        degree = store.degree(node.id)
        if degree <= floor:
            continue
        rows.append(
            {
                "id": node.id,
                "title": node.title[:120],
                "node_kind": node.node_kind.value,
                "degree": degree,
            }
        )
    rows.sort(key=lambda row: int(row["degree"]), reverse=True)
    return rows[:limit]
