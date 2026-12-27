"""Deterministic SPLIT_CONCEPT apply (wrapper vs replacement)."""

from __future__ import annotations

import time
from typing import Any

from app.db.store import ToolContext
from app.graph.mutable_parent import is_genesis_node
from app.graph.mutable_tree import MutableTreeIndex
from app.graph.reorg_rewire import (
    finalize_rewire_edges,
    is_overflow_rewire_alias,
    sub_aliases_with_assigned_neighbors,
)
from app.models import Edge, Node, NodeKind, new_id


def _ancestor_aliases(sub_alias: str) -> bool:
    return is_overflow_rewire_alias(sub_alias)


def _ensure_link(
    ctx: ToolContext,
    source_id: str,
    target_id: str,
    *,
    note: str = "",
) -> None:
    if ctx.store.find_edge(source_id, target_id):
        return
    ctx.store.add_edge(
        Edge(
            _id=new_id("edge"),
            source_id=source_id,
            target_id=target_id,
            note=note,
            project_id=ctx.project_id,
        )
    )


def _rewire_note_from_payload(rewired: dict[str, Any]) -> str:
    return (rewired.get("description") or "").strip()


def _is_mutable_node(ctx: ToolContext, node: Node) -> bool:
    if node.node_kind == NodeKind.ROOT or node.node_kind == NodeKind.CONCEPT_I:
        return False
    return not bool(node.metadata.get("immutable"))


def apply_split_concept(ctx: ToolContext, item: dict[str, Any]) -> dict[str, Any]:
    """Execute a validated ``SPLIT_CONCEPT`` command against the project graph."""
    concept_id = item.get("concept_id")
    if not concept_id:
        raise ValueError("split command missing concept_id")
    target_node = ctx.store.get_node(str(concept_id))
    ctx.store.assert_mutable(str(concept_id))
    sub_concepts = item.get("sub_concepts", [])
    rewired_edges = list(item.get("rewired_edges", []))
    if not sub_concepts and not rewired_edges:
        raise ValueError("split command empty")

    project_id = ctx.project_id
    rewired_edges = finalize_rewire_edges(
        ctx.store,
        project_id,
        str(concept_id),
        rewired_edges,
        is_genesis_split=is_genesis_node(target_node),
        explicit_neighbor_ids=item.get("partition_neighbor_ids"),
    )
    if is_genesis_node(target_node):
        evt = _apply_wrapper_split(ctx, target_node, sub_concepts, rewired_edges, item)
        strategy = "wrapper"
    else:
        evt, ungrouped = _apply_lateral_split(ctx, target_node, sub_concepts, rewired_edges, item)
        strategy = "replacement"
        evt["ungrouped_to_ancestor_count"] = ungrouped

    evt["reorg_strategy"] = strategy
    evt["graph_write"] = True
    return evt


def _apply_wrapper_split(
    ctx: ToolContext,
    target_node: Node,
    sub_concepts: list[dict],
    rewired_edges: list[dict],
    item: dict[str, Any],
) -> dict[str, Any]:
    concept_id = target_node.id
    used_aliases = sub_aliases_with_assigned_neighbors(rewired_edges)
    sub_concepts_to_mint = [sub for sub in sub_concepts if sub.get("sub_id_alias") in used_aliases]
    sub_alias_map: dict[str, str] = {}
    for sub in sub_concepts_to_mint:
        new_sub_id = new_id("hub")
        alias = sub.get("sub_id_alias")
        if alias:
            sub_alias_map[alias] = new_sub_id
        sub_node = Node(
            _id=new_sub_id,
            title=sub.get("title", "Split Sub-Concept"),
            description=sub.get("description", ""),
            node_kind=NodeKind.CONCEPT_M,
            project_id=ctx.project_id,
            metadata={"split_under_genesis": concept_id},
        )
        ctx.store.upsert_node(sub_node)
        ctx.store.set_mutable_parent(new_sub_id, concept_id, ctx.project_id)

    current_edges = ctx.store.list_edges(ctx.project_id)
    deleted_neighbors, ungrouped, rewire_events = _rewire_neighbors(
        ctx,
        split_target_id=concept_id,
        fallback_target_id=concept_id,
        rewired_edges=rewired_edges,
        sub_alias_map=sub_alias_map,
        current_edges=current_edges,
        is_genesis_split=True,
    )

    new_desc = item.get("parent_description") or item.get("hub_description")
    if new_desc:
        target_node.description = str(new_desc).strip()
    parent_title = item.get("parent_title")
    if parent_title and not is_genesis_node(target_node):
        target_node.title = str(parent_title).strip()
    target_node.updated_at = time.time()
    ctx.store.upsert_node(target_node)

    return {
        "event": "reorg_completed",
        "node_id": concept_id,
        "node_title": target_node.title,
        "message": (
            f"Genesis wrapper split: {len(sub_alias_map)} intermediate concept(s) minted, "
            f"{len(deleted_neighbors)} neighbors rewired, {ungrouped} left on Genesis."
        ),
        "rewire_events": rewire_events,
        "timestamp": time.time(),
    }


def _apply_lateral_split(
    ctx: ToolContext,
    target_node: Node,
    sub_concepts: list[dict],
    rewired_edges: list[dict],
    item: dict[str, Any],
) -> tuple[dict[str, Any], int]:
    tree = MutableTreeIndex(ctx.store, ctx.project_id)
    parent_id = tree.parent_of(target_node.id)
    if not parent_id:
        evt = _apply_wrapper_split(ctx, target_node, sub_concepts, rewired_edges, item)
        return evt, 0

    sub_alias_map: dict[str, str] = {}
    if sub_concepts:
        first = sub_concepts[0]
        sub_alias_map[first.get("sub_id_alias", "sub_1")] = target_node.id
        target_node.title = first.get("title", target_node.title)
        target_node.description = first.get("description", target_node.description)
        target_node.updated_at = time.time()
        ctx.store.upsert_node(target_node)

    used_aliases = sub_aliases_with_assigned_neighbors(rewired_edges)
    for sub in sub_concepts[1:]:
        alias = sub.get("sub_id_alias")
        if alias and alias not in used_aliases:
            continue
        new_id_hub = new_id("hub")
        if alias:
            sub_alias_map[alias] = new_id_hub
        sibling = Node(
            _id=new_id_hub,
            title=sub.get("title", "Sibling Concept"),
            description=sub.get("description", ""),
            node_kind=NodeKind.CONCEPT_M,
            project_id=ctx.project_id,
            metadata={"lateral_split_of": target_node.id},
        )
        ctx.store.upsert_node(sibling)

    ctx.store.delete_edges_between(target_node.id, parent_id, ctx.project_id)
    for sub_id in sub_alias_map.values():
        ctx.store.set_mutable_parent(sub_id, parent_id, ctx.project_id)

    deleted, ungrouped, rewire_events = _rewire_neighbors(
        ctx,
        split_target_id=target_node.id,
        fallback_target_id=parent_id,
        rewired_edges=rewired_edges,
        sub_alias_map=sub_alias_map,
        current_edges=ctx.store.list_edges(ctx.project_id),
        is_genesis_split=False,
    )

    parent_title = item.get("parent_title")
    if parent_title:
        parent_node = ctx.store.find_node(parent_id)
        if parent_node and not is_genesis_node(parent_node):
            parent_node.title = str(parent_title).strip()
            parent_node.updated_at = time.time()
            ctx.store.upsert_node(parent_node)

    evt = {
        "event": "reorg_completed",
        "node_id": target_node.id,
        "node_title": target_node.title,
        "parent_id": parent_id,
        "message": (
            f"Replacement split: {len(sub_concepts)} sibling concept(s), "
            f"{len(deleted)} rewired, {ungrouped} promoted to ancestor."
        ),
        "rewire_events": rewire_events,
        "timestamp": time.time(),
    }
    return evt, ungrouped


def _rewire_neighbors(
    ctx: ToolContext,
    *,
    split_target_id: str,
    fallback_target_id: str,
    rewired_edges: list[dict],
    sub_alias_map: dict[str, str],
    current_edges: list[Edge],
    is_genesis_split: bool,
) -> tuple[set[str], int, list[dict[str, Any]]]:
    deleted_neighbors: set[str] = set()
    ungrouped_count = 0
    rewire_events: list[dict[str, Any]] = []
    ts = time.time()
    for rewired in rewired_edges:
        neighbor_id = rewired.get("neighbor_id")
        raw_alias = rewired.get("connect_to_sub_alias") or ""
        preset_target = rewired.get("connect_to_target_id")
        if not neighbor_id:
            continue
        if preset_target and neighbor_id == preset_target:
            continue
        if neighbor_id not in deleted_neighbors:
            for old_edge in list(current_edges):
                if (
                    old_edge.source_id == neighbor_id and old_edge.target_id == split_target_id
                ) or (old_edge.source_id == split_target_id and old_edge.target_id == neighbor_id):
                    ctx.store.remove_edge(old_edge.id)
            deleted_neighbors.add(neighbor_id)

        used_overflow_fallback = False
        if preset_target:
            target_id = preset_target
        elif _ancestor_aliases(raw_alias):
            target_id = fallback_target_id
            ungrouped_count += 1
            used_overflow_fallback = True
        else:
            target_id = sub_alias_map.get(raw_alias)
        if not target_id:
            target_id = fallback_target_id
            ungrouped_count += 1
            used_overflow_fallback = True

        rewire_note = _rewire_note_from_payload(rewired)
        _ensure_link(ctx, neighbor_id, target_id, note=rewire_note)

        neighbor_node = ctx.store.get_node(neighbor_id)
        target_node = ctx.store.get_node(target_id)
        if (
            neighbor_node
            and target_node
            and _is_mutable_node(ctx, neighbor_node)
            and _is_mutable_node(ctx, target_node)
        ):
            ctx.store.set_mutable_parent(neighbor_id, target_id, ctx.project_id)

        rewire_events.append(
            {
                "source_id": neighbor_id,
                "target_id": target_id,
                "overflow_fallback": used_overflow_fallback,
                "timestamp": ts,
            }
        )
    return deleted_neighbors, ungrouped_count, rewire_events
