from app.agents.workers.reorg import reorg_worker
from app.db import ToolContext
from app.models import NodeKind
from app.tools import reorg as reorg_tools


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
