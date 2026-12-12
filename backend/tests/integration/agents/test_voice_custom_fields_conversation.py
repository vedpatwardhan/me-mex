"""Custom fields must reach the Conversation LLM on the voice plane (02 §3)."""

import pytest
from tests.colab_markers import LLM
from tests.sse_util import iter_sse_data

pytestmark = [pytest.mark.dock_turn_plane, *LLM]


def test_conversation_turn_stream_passes_custom_fields_to_llm(client, project):
    r = client.post(
        "/api/conversation/turn/stream",
        json={
            "text": "what is my name?",
            "thread_id": "voice-fields",
            "context_json": {
                "dock_turn": True,
                "active_project_id": project.id,
                "custom_fields": {"name": "Ved"},
            },
        },
    )
    assert r.status_code == 200
    end = next(c for c in iter_sse_data(r) if c.get("type") == "turn_end")
    reply = (end.get("reply") or "").lower()
    assert "ved" in reply


@pytest.mark.dock_turn_plane
def test_rest_conversation_worker_passes_custom_fields(client, project):
    r = client.post(
        "/api/agent/turn",
        json={
            "text": "what is my name?",
            "thread_id": "rest-fields",
            "context_json": {
                "active_project_id": project.id,
                "custom_fields": {"name": "Ved"},
            },
        },
    )
    assert r.status_code == 200
    body = r.json()
    reply = (body.get("reply") or "").lower()
    assert "ved" in reply
