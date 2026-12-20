from uuid import uuid4

import pytest
from app.agents.hitl import scope_proposal
from app.agents.session import session_plane
from app.api import routes
from app.services.checkpoints import JsonCheckpointStore
from tests.colab_markers import LLM
from tests.dock_turn_http import (
    post_conversation_turn_stream,
    turn_had_graph_write,
    wait_job_terminal,
)

pytestmark = [pytest.mark.dock_turn_plane, *LLM]


def test_p1_empty_scope_forces_project_scope_worker(client, store, empty_project):
    end, _ = post_conversation_turn_stream(
        client,
        text="create root with this gist",
        thread_id="p1-gate",
        project_id=empty_project.id,
        custom_fields={
            "force_gist_commit": True,
            "title": "Paper",
            "gist": "Short gist body",
        },
    )
    assert (
        end.get("worker_kind") == "project_scope"
        or (end.get("details") or {}).get("route") == "project_scope"
    )
    roots = [n for n in store.list_nodes(empty_project.id) if n.node_kind.value == "ROOT"]
    assert not roots


def test_p1_save_scope(client, store, project):
    end, _ = post_conversation_turn_stream(
        client,
        text="save scope: Robotics manipulation and sim-to-real transfer.",
        thread_id="p1",
        project_id=project.id,
        custom_fields={"force_scope_commit": True},
    )
    assert turn_had_graph_write(end), end
    if end.get("job_id"):
        wait_job_terminal(str(end["job_id"]))
    assert "manipulation" in store.get_project(project.id).introduction


def test_p1_save_scope_proposes_without_force(client, store, project):
    end, _ = post_conversation_turn_stream(
        client,
        text="save scope: Robotics manipulation and sim-to-real transfer.",
        thread_id="p1-propose",
        project_id=project.id,
    )
    assert turn_had_graph_write(end), end
    if end.get("job_id"):
        wait_job_terminal(str(end["job_id"]))
    intro = (store.get_project(project.id).introduction or "").strip()
    assert "manipulation" in intro.lower() or "sim" in intro.lower()


def test_p1_approve_scope_commits(client, store, project):
    end, _ = post_conversation_turn_stream(
        client,
        text="Warehouse pick-and-place with sim-to-real gaps.",
        thread_id="p1-approve",
        project_id=project.id,
    )
    assert turn_had_graph_write(end), end
    if end.get("job_id"):
        wait_job_terminal(str(end["job_id"]))
    intro = (store.get_project(project.id).introduction or "").lower()
    assert "sim" in intro or "warehouse" in intro


def test_p1_scope_proposal_summarizes_and_revises_conversation(
    client, empty_project, store, tmpdir_checkpoint, monkeypatch
):
    checkpoint = JsonCheckpointStore(str(tmpdir_checkpoint))
    monkeypatch.setattr(scope_proposal, "_checkpoint", checkpoint)
    monkeypatch.setattr(session_plane, "_checkpoint", checkpoint)
    monkeypatch.setattr(routes, "_checkpoints", checkpoint)
    thread_id = f"p1-revisable-summary-{uuid4().hex}"
    for text in (
        "My project scope is robotic manipulation for warehouse picking.",
        "My project scope is actually focused on sim-to-real transfer robustness.",
    ):
        end, _ = post_conversation_turn_stream(
            client,
            text=text,
            thread_id=thread_id,
            project_id=empty_project.id,
        )
        assert (
            end.get("worker_kind") == "project_scope"
            or (end.get("details") or {}).get("route") == "project_scope"
        )
        if end.get("job_id"):
            wait_job_terminal(str(end["job_id"]), timeout_s=180.0)

    intro = (store.get_project(empty_project.id).introduction or "").strip()
    assert len(intro) >= 40
    assert "robot" in intro.lower() or "sim" in intro.lower() or "warehouse" in intro.lower()
