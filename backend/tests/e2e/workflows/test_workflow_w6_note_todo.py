from app.models import NodeKind
from tests.colab_markers import LLM

pytestmark = LLM


def test_w6_note_and_promote(client, store, project_scoped):
    pid = project_scoped.id
    client.post(
        "/api/agent/turn",
        json={
            "text": "create todo: Read ERA paper",
            "thread_id": "w6",
            "context_json": {"active_project_id": pid},
        },
    )
    todos = [n for n in store.list_nodes(pid) if n.node_kind == NodeKind.TODO]
    assert todos
    tid = todos[0].id
    r = client.post(
        "/api/agent/turn",
        json={
            "text": "promote the todo to a concept",
            "thread_id": "w6b",
            "context_json": {
                "active_project_id": pid,
                "custom_fields": {"promote_todo_id": tid},
            },
        },
    )
    assert r.json()["graph_write"] is True
    assert store.get_node(tid).node_kind == NodeKind.CONCEPT_M
