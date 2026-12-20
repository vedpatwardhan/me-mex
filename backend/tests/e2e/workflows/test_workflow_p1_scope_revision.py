"""P1 scope: incremental correction vs full replace (live agents, auto-commit)."""

from uuid import uuid4

import pytest
from app.agents.hitl import scope_proposal
from app.agents.session import session_plane
from app.api import routes
from app.services.checkpoints import JsonCheckpointStore
from tests.colab_markers import LLM
from tests.dock_turn_http import post_conversation_turn_stream, wait_job_terminal

pytestmark = [pytest.mark.dock_turn_plane, *LLM]


def test_p1_scope_incremental_correction_keeps_baseline(
    client, empty_project, store, tmpdir_checkpoint, monkeypatch
):
    checkpoint = JsonCheckpointStore(str(tmpdir_checkpoint))
    monkeypatch.setattr(scope_proposal, "_checkpoint", checkpoint)
    monkeypatch.setattr(session_plane, "_checkpoint", checkpoint)
    monkeypatch.setattr(routes, "_checkpoints", checkpoint)

    baseline = (
        "Explore recursive self-improvement (RSI): autonomous model improvement via "
        "weights-based programming, distillation, and research papers."
    )
    thread_id = f"p1-incremental-{uuid4().hex}"
    store.update_project_scope(empty_project.id, baseline)
    scope_proposal.update_scope_proposal(thread_id, baseline)

    end, _ = post_conversation_turn_stream(
        client,
        text="Small fix: say weight-based programming, not weights-based.",
        thread_id=thread_id,
        project_id=empty_project.id,
    )
    assert end.get("worker_kind") == "project_scope"
    if end.get("job_id"):
        wait_job_terminal(str(end["job_id"]), timeout_s=180.0)
    intro = store.get_project(empty_project.id).introduction or ""
    assert "weight-based" in intro or "weights-based" in intro
    assert "RSI" in intro or "recursive" in intro.lower()


def test_p1_scope_full_replace(client, empty_project, store, tmpdir_checkpoint, monkeypatch):
    checkpoint = JsonCheckpointStore(str(tmpdir_checkpoint))
    monkeypatch.setattr(scope_proposal, "_checkpoint", checkpoint)
    monkeypatch.setattr(session_plane, "_checkpoint", checkpoint)
    monkeypatch.setattr(routes, "_checkpoints", checkpoint)

    baseline = "Robotics manipulation for warehouse picking."
    thread_id = f"p1-replace-{uuid4().hex}"
    store.update_project_scope(empty_project.id, baseline)
    scope_proposal.update_scope_proposal(thread_id, baseline)

    end, _ = post_conversation_turn_stream(
        client,
        text="Start over — this project is computational biology, not robotics.",
        thread_id=thread_id,
        project_id=empty_project.id,
    )
    assert end.get("worker_kind") == "project_scope"
    if end.get("job_id"):
        wait_job_terminal(str(end["job_id"]), timeout_s=180.0)
    intro = (store.get_project(empty_project.id).introduction or "").lower()
    assert "biology" in intro or "protein" in intro or "computational" in intro
