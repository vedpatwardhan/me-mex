from unittest.mock import patch

from app.agents.workers.reorg import reorg_worker
from app.db import ToolContext
from app.models import Edge, Node, NodeKind, new_id
from app.tools import reorg as reorg_tools


def test_create_mutable_todo_via_worker(store, project):
    ctx = ToolContext(project_id=project.id, thread_id="reorg-todo", store=store)
    out = reorg_worker(
        ctx,
        {
            "supervisor_decision": {
                "intent": "create_mutable",
                "node_kind": "TODO",
                "title": "Read ERA paper",
                "content": "Read ERA paper",
            },
        },
    )
    assert out.get("graph_write") is True
    node = store.get_node(out["result"]["node_id"])
    assert node.node_kind == NodeKind.TODO


def test_create_mutable_note_via_worker(store, project):
    ctx = ToolContext(project_id=project.id, thread_id="reorg-note", store=store)
    out = reorg_worker(
        ctx,
        {
            "supervisor_decision": {
                "intent": "create_mutable",
                "node_kind": "NOTE",
                "title": "Scratch",
                "content": "Remember this idea.",
            },
        },
    )
    assert out.get("graph_write") is True
    node_id = out["result"]["node_id"]
    node = store.get_node(node_id)
    assert node.node_kind == NodeKind.NOTE
    assert node.title == "Scratch"


def test_update_mutable_uses_reorg_tools(store, project):
    ctx = ToolContext(project_id=project.id, thread_id="reorg-upd", store=store)
    created = reorg_tools.create_mutable_node(ctx, node_kind="CONCEPT_M", title="Hub", body="old")
    out = reorg_worker(
        ctx,
        {
            "supervisor_decision": {
                "intent": "update_mutable",
                "target_id": created["node_id"],
                "title": "Hub v2",
                "content": "new body",
            },
        },
    )
    assert out.get("graph_write") is True
    node = store.get_node(created["node_id"])
    assert node.title == "Hub v2"
    assert node.description == "new body"


def test_propose_reorg_hub_card_only(store, project):
    ctx = ToolContext(project_id=project.id, thread_id="reorg-propose", store=store)
    hub_id = new_id("hub")
    store.upsert_node(
        Node(
            _id=hub_id,
            title="Busy",
            description="",
            node_kind=NodeKind.CONCEPT_M,
            project_id=project.id,
        )
    )
    for i in range(3):
        nid = new_id("note")
        store.upsert_node(
            Node(
                _id=nid,
                title=f"x{i}",
                description="",
                node_kind=NodeKind.NOTE,
                project_id=project.id,
            )
        )
        store.add_edge(
            Edge(_id=new_id("e"), source_id=hub_id, target_id=nid, project_id=project.id)
        )
    out = reorg_worker(
        ctx,
        {"supervisor_decision": {"intent": "propose_reorg", "target_id": hub_id}},
    )
    assert out.get("graph_write") is False
    assert out.get("approval_id")
    pending = store.list_pending(project.id, "reorg-propose")[0]
    prop_id = pending.payload.get("proposal_id")
    prop_doc = store._db.reorg_proposals.find_one({"_id": prop_id})
    assert prop_doc
    assert "moves" not in prop_doc


def test_approve_reorg_applies_split(store, project):
    ctx = ToolContext(project_id=project.id, thread_id="reorg-approve", store=store)
    genesis_id = project.genesis_node_id
    notes = []
    for i in range(2):
        nid = new_id("note")
        store.upsert_node(
            Node(
                _id=nid,
                title=f"L{i}",
                description="",
                node_kind=NodeKind.NOTE,
                project_id=project.id,
            )
        )
        store.add_edge(
            Edge(_id=new_id("e"), source_id=genesis_id, target_id=nid, project_id=project.id)
        )
        notes.append(nid)
    prop = reorg_tools.write_reorg_proposal(
        ctx,
        proposal={"before": {"hub_id": genesis_id, "degree": 2}},
    )
    from app.tools import dock

    approval_id = dock.enqueue_pending_approval(
        ctx,
        approval_type="reorg",
        title="Split?",
        payload={"proposal_id": prop["proposal_id"], "before": {"hub_id": genesis_id}},
    )
    split_command = {
        "action": "SPLIT_CONCEPT",
        "concept_id": genesis_id,
        "parent_title": "Genesis",
        "parent_description": "After",
        "partition_neighbor_ids": notes,
        "sub_concepts": [
            {"sub_id_alias": "sub_1", "title": "G", "description": "Grouped neighbors theme."},
        ],
        "rewired_edges": [
            {"neighbor_id": notes[0], "connect_to_sub_alias": "sub_1"},
            {"neighbor_id": notes[1], "connect_to_sub_alias": "sub_1"},
        ],
    }
    with patch(
        "app.agents.reorg.commit.build_split_command_for_hub",
        return_value=split_command,
    ):
        out = reorg_worker(
            ctx,
            {
                "supervisor_decision": {"intent": "approve_reorg", "target_id": approval_id},
                "user_text": "group both notes together",
            },
        )
    assert out.get("graph_write") is True
