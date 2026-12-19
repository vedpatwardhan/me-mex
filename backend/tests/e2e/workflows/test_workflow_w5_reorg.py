import pytest
from app.models import Edge, Node, NodeKind, new_id
from tests.colab_markers import LLM
from tests.dock_turn_http import post_conversation_turn_stream, wait_job_terminal

pytestmark = [pytest.mark.dock_turn_plane, *LLM]


def _crowded_hub(store, project_id: str) -> str:
    hub_id = new_id("hub")
    store.upsert_node(
        Node(
            _id=hub_id,
            title="Crowded",
            description="",
            node_kind=NodeKind.CONCEPT_M,
            project_id=project_id,
        )
    )
    for i in range(9):
        nid = new_id("n")
        store.upsert_node(
            Node(
                _id=nid,
                title=f"L{i}",
                description="",
                node_kind=NodeKind.NOTE,
                project_id=project_id,
            )
        )
        store.add_edge(
            Edge(_id=new_id("e"), source_id=hub_id, target_id=nid, project_id=project_id)
        )
    return hub_id


def test_w5_reorg_preview_then_apply(client, store, project_scoped):
    pid = project_scoped.id
    _crowded_hub(store, pid)
    end, _ = post_conversation_turn_stream(
        client,
        text="split this crowded hub",
        thread_id="w5",
        project_id=pid,
    )
    assert end.get("graph_write") is False
    aid = (end.get("details") or {}).get("approval_id")
    if not aid and end.get("job_id"):
        job = wait_job_terminal(str(end["job_id"]))
        output = (job or {}).get("output") or {}
        aid = output.get("approval_id")
    assert aid
    client.post(
        "/api/agent/resume",
        json={
            "thread_id": "w5",
            "approval_id": aid,
            "action": "approve",
            "context_json": {"active_project_id": pid},
        },
    )
