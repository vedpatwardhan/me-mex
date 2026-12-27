import pytest
from app.models import Edge, Node, NodeKind, new_id
from tests.colab_markers import LLM_AND_SCORER
from tests.dock_turn_http import post_conversation_turn_stream, wait_job_terminal

pytestmark = [pytest.mark.dock_turn_plane, *LLM_AND_SCORER]


def test_w11_retrieval_highlight(client, store, project_scoped):
    pid = project_scoped.id
    seed = Node(
        _id=new_id("seed"),
        title="Manipulation",
        description="",
        node_kind=NodeKind.CONCEPT_M,
        project_id=pid,
    )
    store.upsert_node(seed)
    leaf = Node(
        _id=new_id("leaf"),
        title="Policy",
        description="",
        node_kind=NodeKind.CONCEPT_M,
        project_id=pid,
    )
    store.upsert_node(leaf)
    store.add_edge(Edge(_id=new_id("e"), source_id=seed.id, target_id=leaf.id, project_id=pid))
    end, _ = post_conversation_turn_stream(
        client,
        text="what relates to manipulation?",
        thread_id="w11",
        project_id=pid,
        context_json={"selected_node_ids": [seed.id]},
    )
    assert end.get("graph_write") is False
    if end.get("job_id"):
        wait_job_terminal(str(end["job_id"]))
    assert store.get_highlight_ids("w11")
