import pytest
from app.models import NodeKind
from tests.colab_markers import LLM
from tests.dock_turn_http import post_conversation_turn_stream

pytestmark = [pytest.mark.dock_turn_plane, *LLM]


def test_w6_create_todo(client, store, project_scoped):
    pid = project_scoped.id
    post_conversation_turn_stream(
        client,
        text="create todo: Read ERA paper",
        thread_id="w6",
        project_id=pid,
    )
    todos = [n for n in store.list_nodes(pid) if n.node_kind == NodeKind.TODO]
    assert todos
    assert todos[0].title
