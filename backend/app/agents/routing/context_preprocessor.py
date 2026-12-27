"""Deterministic turn prep helpers (scope flags, link-menu rows, crowded hubs).

Dock ``custom_fields`` live on ``turn_context`` and Supervisor human JSON only—not merged onto ``text``.
"""

from __future__ import annotations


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
