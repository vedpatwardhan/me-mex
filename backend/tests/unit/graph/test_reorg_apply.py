"""Deterministic split apply without partition LLM."""

from app.db import ToolContext
from app.graph.constants import MUTABLE_PARENT_META_KEY
from app.graph.reorg_apply import apply_split_concept
from app.models import Edge, Node, NodeKind, new_id


def _genesis_tree(store, project_id: str, genesis_id: str) -> tuple[str, list[str]]:
    notes = []
    for i in range(4):
        nid = new_id("note")
        store.upsert_node(
            Node(
                _id=nid,
                title=f"N{i}",
                description="",
                node_kind=NodeKind.NOTE,
                project_id=project_id,
            )
        )
        store.add_edge(
            Edge(_id=new_id("e"), source_id=genesis_id, target_id=nid, project_id=project_id)
        )
        notes.append(nid)
    return genesis_id, notes


def test_wrapper_split_mints_subs_and_sets_parents(store, project):
    ctx = ToolContext(project_id=project.id, thread_id="split", store=store)
    genesis_id = project.genesis_node_id
    _, notes = _genesis_tree(store, project.id, genesis_id)

    split_command = {
        "action": "SPLIT_CONCEPT",
        "concept_id": genesis_id,
        "parent_title": "Genesis",
        "parent_description": "Umbrella after split",
        "partition_neighbor_ids": notes,
        "sub_concepts": [
            {"sub_id_alias": "sub_1", "title": "Group A", "description": "Theme A for linking."},
        ],
        "rewired_edges": [
            {
                "neighbor_id": notes[0],
                "connect_to_sub_alias": "sub_1",
                "description": "a",
            },
            {
                "neighbor_id": notes[1],
                "connect_to_sub_alias": "sub_1",
                "description": "b",
            },
            {"neighbor_id": notes[2], "connect_to_sub_alias": "EVERYTHING"},
            {"neighbor_id": notes[3], "connect_to_sub_alias": "EVERYTHING"},
        ],
    }
    out = apply_split_concept(ctx, split_command)
    assert out.get("event") == "reorg_completed"
    hubs = [
        n
        for n in store.list_nodes(project.id)
        if n.node_kind == NodeKind.CONCEPT_M and n.id != genesis_id
    ]
    assert len(hubs) == 1
    sub = hubs[0]
    assert sub.metadata.get(MUTABLE_PARENT_META_KEY) == genesis_id
    n0 = store.get_node(notes[0])
    assert n0.metadata.get(MUTABLE_PARENT_META_KEY) == sub.id


def test_set_mutable_parent_on_relocate(store, project):
    ctx = ToolContext(project_id=project.id, thread_id="rel", store=store)
    from app.tools import reorg

    hub = reorg.create_mutable_node(ctx, node_kind="CONCEPT_M", title="H", body="")
    child = reorg.create_mutable_node(ctx, node_kind="NOTE", title="C", body="")
    reorg.relocate_under_parent(ctx, node_id=child["node_id"], new_parent_id=hub["node_id"])
    node = store.get_node(child["node_id"])
    assert node.metadata.get(MUTABLE_PARENT_META_KEY) == hub["node_id"]
