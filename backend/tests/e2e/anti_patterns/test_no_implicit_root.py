import pytest
from tests.colab_markers import LLM
from tests.dock_turn_http import post_conversation_turn_stream

pytestmark = [pytest.mark.dock_turn_plane, *LLM]


def test_gist_question_no_implicit_root(client, store, project):
    post_conversation_turn_stream(
        client,
        text="What's the gist?",
        thread_id="ap1",
        project_id=project.id,
    )
    kinds = {n.node_kind.value for n in store.list_nodes(project.id)}
    assert "ROOT" not in kinds
