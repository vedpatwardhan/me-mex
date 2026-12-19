import pytest
from app.models import NodeKind
from tests.colab_markers import LLM
from tests.dock_turn_http import (
    post_conversation_turn_stream,
    turn_had_graph_write,
    wait_job_terminal,
)

pytestmark = [pytest.mark.dock_turn_plane, *LLM]


def test_w6_note_and_promote(client, store, project_scoped):
    pid = project_scoped.id
    post_conversation_turn_stream(
        client,
        text="create todo: Read ERA paper",
        thread_id="w6",
        project_id=pid,
    )
    todos = [n for n in store.list_nodes(pid) if n.node_kind == NodeKind.TODO]
    assert todos
    tid = todos[0].id
    end, _ = post_conversation_turn_stream(
        client,
        text="promote the todo to a concept",
        thread_id="w6b",
        project_id=pid,
        custom_fields={"promote_todo_id": tid},
    )
    assert turn_had_graph_write(end), end
    if end.get("job_id"):
        wait_job_terminal(str(end["job_id"]))
    assert store.get_node(tid).node_kind == NodeKind.CONCEPT_M
