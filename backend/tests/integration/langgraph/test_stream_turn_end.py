import pytest
from tests.dock_turn_http import post_conversation_turn_stream

pytestmark = pytest.mark.dock_turn_plane


def test_astream_emits_turn_end(store, project_scoped, client):
    pid = project_scoped.id
    end, chunks = post_conversation_turn_stream(
        client,
        text="hello",
        thread_id="stream-end",
        project_id=pid,
    )
    assert chunks
    assert end["type"] == "turn_end"
    assert "reply" in end
