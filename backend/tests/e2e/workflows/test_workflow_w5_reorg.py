from uuid import uuid4

import pytest
from app.models import Edge, Node, NodeKind, new_id
from tests.colab_markers import LLM
from tests.dock_turn_http import (
    post_conversation_turn_stream,
    reorg_preview_approval_id,
    wait_job_terminal,
)

pytestmark = [pytest.mark.dock_turn_plane, *LLM]


def _crowded_hub(store, project_id: str) -> str:
    hub_id = new_id("hub")
    store.upsert_node(
        Node(
            _id=hub_id,
            title="Crowded",
            description="",
            node_kind=NodeKind.CONCEPT_M,
            project_id=project_id,
        )
    )
    for i in range(9):
        nid = new_id("n")
        store.upsert_node(
            Node(
                _id=nid,
                title=f"L{i}",
                description="",
                node_kind=NodeKind.NOTE,
                project_id=project_id,
            )
        )
        store.add_edge(
            Edge(_id=new_id("e"), source_id=hub_id, target_id=nid, project_id=project_id)
        )
    return hub_id


def test_w5_reorg_preview_then_apply(client, store, project_scoped):
    pid = project_scoped.id
    hub_id = _crowded_hub(store, pid)
    thread_id = f"w5-preview-{uuid4().hex}"
    end, _ = post_conversation_turn_stream(
        client,
        text=f"propose a reorg split for hub {hub_id}",
        thread_id=thread_id,
        project_id=pid,
    )
    assert end.get("graph_write") is False
    aid = reorg_preview_approval_id(store, pid, thread_id, end)
    split_notes = [
        n.id
        for n in store.list_nodes(pid)
        if n.node_kind == NodeKind.NOTE and store.degree(n.id) == 1
    ][:4]
    split_command = {
        "action": "SPLIT_CONCEPT",
        "concept_id": next(
            n.id
            for n in store.list_nodes(pid)
            if n.title == "Crowded" and n.node_kind == NodeKind.CONCEPT_M
        ),
        "parent_title": "Crowded",
        "parent_description": "Split umbrella after user guidance.",
        "partition_neighbor_ids": split_notes,
        "sub_concepts": [
            {"sub_id_alias": "sub_1", "title": "A", "description": "First group theme for notes."},
            {"sub_id_alias": "sub_2", "title": "B", "description": "Second group theme for notes."},
        ],
        "rewired_edges": [
            {"neighbor_id": split_notes[0], "connect_to_sub_alias": "sub_1"},
            {"neighbor_id": split_notes[1], "connect_to_sub_alias": "sub_1"},
            {"neighbor_id": split_notes[2], "connect_to_sub_alias": "sub_2"},
            {"neighbor_id": split_notes[3], "connect_to_sub_alias": "sub_2"},
        ],
    }
    from unittest.mock import patch

    with patch(
        "app.agents.reorg.partition.build_split_command_for_hub",
        return_value=split_command,
    ):
        approve_thread = f"w5-approve-{uuid4().hex}"
        end2, _ = post_conversation_turn_stream(
            client,
            text=f"approve the reorg preview {aid}: group neighbors into two sub-hubs",
            thread_id=approve_thread,
            project_id=pid,
            custom_fields={"approval_id": aid},
        )
    if end2.get("job_id"):
        job = wait_job_terminal(str(end2["job_id"]))
        assert (job or {}).get("output", {}).get("graph_write") is True
    else:
        assert end2.get("graph_write") is True
