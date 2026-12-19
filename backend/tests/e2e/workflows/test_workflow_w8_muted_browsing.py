"""W8 — muted session: no uplink text required; canvas context via custom_fields still routes."""

import pytest
from app.models import Node, NodeKind, new_id
from tests.colab_markers import LLM
from tests.dock_turn_http import post_conversation_turn_stream

pytestmark = [pytest.mark.dock_turn_plane, *LLM]


def test_w8_muted_turn_uses_custom_fields(client, store, project_scoped):
    pid = project_scoped.id
    hub = Node(
        _id=new_id("hub"),
        title="Hub",
        description="",
        node_kind=NodeKind.CONCEPT_M,
        project_id=pid,
    )
    store.upsert_node(hub)
    end, _ = post_conversation_turn_stream(
        client,
        text="",
        thread_id="w8",
        project_id=pid,
        context_json={
            "muted": True,
            "selected_node_ids": [hub.id],
            "custom_fields": {"intent": "summarize_selection"},
        },
    )
    assert end.get("reply")
    assert end.get("graph_write") is False
