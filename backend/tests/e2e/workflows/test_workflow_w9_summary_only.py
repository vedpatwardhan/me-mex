import pytest
from tests.colab_markers import LLM
from tests.dock_turn_http import post_conversation_turn_stream

pytestmark = [pytest.mark.dock_turn_plane, *LLM]


def test_w9_summarize_no_graph_write(client, store, project_scoped):
    pid = project_scoped.id
    before = len(store.list_nodes(pid))
    end, _ = post_conversation_turn_stream(
        client,
        text="summarize this thread",
        thread_id="w9",
        project_id=pid,
    )
    assert end.get("graph_write") is False
    assert len(store.list_nodes(pid)) == before
