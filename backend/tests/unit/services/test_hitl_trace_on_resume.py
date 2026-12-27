from pathlib import Path
from unittest.mock import patch

from app.agents.hitl.approval_resume import resume_approval
from app.db import ToolContext
from app.models import Node, NodeKind, PendingApproval, new_id
from app.tools import reorg as reorg_tools


def test_reorg_approve_appends_hitl_trace(store, project, monkeypatch, tmp_path: Path):
    monkeypatch.setenv("DECISION_TRACE_DIR", str(tmp_path))
    monkeypatch.setattr("app.config.settings.DECISION_TRACE_ENABLED", True)

    ctx = ToolContext(project_id=project.id, thread_id="voice-global", store=store)
    hub_id = new_id("hub")
    store.upsert_node(
        Node(
            _id=hub_id,
            title="Busy",
            description="",
            node_kind=NodeKind.CONCEPT_M,
            project_id=project.id,
        )
    )
    note_ids = []
    for i in range(2):
        nid = new_id("note")
        note_ids.append(nid)
        store.upsert_node(
            Node(
                _id=nid,
                title=f"n{i}",
                description="",
                node_kind=NodeKind.NOTE,
                project_id=project.id,
            )
        )

    prop = reorg_tools.write_reorg_proposal(
        ctx,
        proposal={"before": {"hub_id": hub_id, "neighbor_ids": note_ids}},
    )
    item = PendingApproval(
        _id="ap_reorg",
        project_id=project.id,
        thread_id="voice-global",
        approval_type="reorg",
        title="Split hub",
        payload={
            "proposal_id": prop["proposal_id"],
            "before": {"hub_id": hub_id},
            "neighbor_preview": [{"id": nid, "title": "n"} for nid in note_ids],
        },
        status="pending",
    )
    store.enqueue_approval(item)

    split_command = {
        "action": "SPLIT_CONCEPT",
        "concept_id": hub_id,
        "parent_title": "Busy",
        "parent_description": "After",
        "partition_neighbor_ids": note_ids,
        "sub_concepts": [],
        "rewired_edges": [
            {"neighbor_id": note_ids[0], "connect_to_sub_alias": "EVERYTHING"},
            {"neighbor_id": note_ids[1], "connect_to_sub_alias": "EVERYTHING"},
        ],
    }
    with patch(
        "app.agents.reorg.commit.build_split_command_for_hub",
        return_value=split_command,
    ):
        resume_approval(
            store=store,
            project_id=project.id,
            thread_id="voice-global",
            approval_id="ap_reorg",
            action="approve",
            context_json={"user_text": "overflow both"},
        )

    files = list((tmp_path / project.id).glob("*.jsonl"))
    assert files
    text = files[0].read_text(encoding="utf-8")
    assert "reorg_hitl" in text
    assert "label_relevance" in text


def test_link_approve_via_resume_raises(store, project):
    item = PendingApproval(
        _id="ap_link",
        project_id=project.id,
        thread_id="t1",
        approval_type="link",
        title="Connect",
        payload={"root_id": "r1", "candidates": []},
        status="pending",
    )
    store.enqueue_approval(item)
    try:
        resume_approval(
            store=store,
            project_id=project.id,
            thread_id="t1",
            approval_id="ap_link",
            action="approve",
        )
        raised = False
    except ValueError as exc:
        raised = True
        assert "link" in str(exc).lower()
    assert raised
