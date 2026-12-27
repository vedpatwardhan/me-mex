"""Metadata-backed mutable tree parent links."""

from __future__ import annotations

from app.models import Node, NodeKind


def is_genesis_node(node: Node) -> bool:
    """True for project genesis hub (wrapper split strategy)."""
    title = (node.title or "").strip().lower()
    return bool(node.metadata.get("genesis")) or title in ("genesis", "everything")


def legacy_infer_mutable_parent_id(
    child_id: str,
    edges: list,
    node_map: dict[str, Node],
) -> str | None:
    """One-time fallback: infer parent from legacy SUBSET edge descriptions."""
    child = node_map.get(child_id)
    if not child:
        return None
    for e in edges:
        desc = (getattr(e, "note", None) or "").upper()
        if "SUBSET" not in desc:
            continue
        if e.source_id != child_id:
            continue
        parent = node_map.get(e.target_id)
        if (
            parent
            and parent.node_kind not in (NodeKind.ROOT, NodeKind.CONCEPT_I)
            and not parent.metadata.get("immutable")
        ):
            return e.target_id
    return None
