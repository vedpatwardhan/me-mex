import pytest
from tests.colab_markers import LLM
from tests.sse_util import iter_sse_data

pytestmark = [pytest.mark.dock_turn_plane, *LLM]


def test_w9_dock_summary_path(client, project, dock_context_json):
    r = client.post(
        "/api/conversation/turn/stream",
        json={
            "text": "Summarize this link without writing the graph",
            "thread_id": "w9-dock-summary",
            "context_json": dock_context_json,
        },
    )
    assert r.status_code == 200
    for chunk in iter_sse_data(r):
        if chunk.get("type") == "turn_end":
            assert chunk.get("reply")
            return
    pytest.fail("no turn_end")
