from uuid import uuid4

from app.services.checkpoints import JsonCheckpointStore
from tests.colab_markers import LLM

pytestmark = LLM


def test_p1_empty_scope_forces_project_scope_worker(client, store, empty_project):
    r = client.post(
        "/api/agent/turn",
        json={
            "text": "create root with this gist",
            "thread_id": "p1-gate",
            "context_json": {
                "active_project_id": empty_project.id,
                "custom_fields": {
                    "force_gist_commit": True,
                    "title": "Paper",
                    "gist": "Short gist body",
                },
            },
        },
    )
    assert r.status_code == 200
    body = r.json()
    assert body["worker"] == "project_scope"
    roots = [n for n in store.list_nodes(empty_project.id) if n.node_kind.value == "ROOT"]
    assert not roots


def test_p1_save_scope(client, store, project):
    r = client.post(
        "/api/agent/turn",
        json={
            "text": "save scope: Robotics manipulation and sim-to-real transfer.",
            "thread_id": "p1",
            "context_json": {
                "active_project_id": project.id,
                "custom_fields": {"force_scope_commit": True},
            },
        },
    )
    assert r.status_code == 200
    assert r.json()["graph_write"] is True
    assert "manipulation" in store.get_project(project.id).introduction


def test_p1_save_scope_proposes_without_force(client, store, project):
    r = client.post(
        "/api/agent/turn",
        json={
            "text": "save scope: Robotics manipulation and sim-to-real transfer.",
            "thread_id": "p1-propose",
            "context_json": {"active_project_id": project.id},
        },
    )
    assert r.status_code == 200
    body = r.json()
    assert body["graph_write"] is True
    intro = (store.get_project(project.id).introduction or "").strip()
    assert "manipulation" in intro.lower() or "sim" in intro.lower()


def test_p1_approve_scope_commits(client, store, project):
    r = client.post(
        "/api/agent/turn",
        json={
            "text": "Warehouse pick-and-place with sim-to-real gaps.",
            "thread_id": "p1-approve",
            "context_json": {"active_project_id": project.id},
        },
    )
    assert r.status_code == 200
    assert r.json()["graph_write"] is True
    intro = (store.get_project(project.id).introduction or "").lower()
    assert "sim" in intro or "warehouse" in intro


def test_p1_scope_proposal_summarizes_and_revises_conversation(
    client, empty_project, store, tmpdir_checkpoint, monkeypatch
):
    from app.agents import scope_proposal, session_plane
    from app.api import routes

    checkpoint = JsonCheckpointStore(str(tmpdir_checkpoint))
    monkeypatch.setattr(scope_proposal, "_checkpoint", checkpoint)
    monkeypatch.setattr(session_plane, "_checkpoint", checkpoint)
    monkeypatch.setattr(routes, "_checkpoints", checkpoint)
    thread_id = f"p1-revisable-summary-{uuid4().hex}"
    for text in (
        "My project scope is robotic manipulation for warehouse picking.",
        "My project scope is actually focused on sim-to-real transfer robustness.",
    ):
        response = client.post(
            "/api/agent/turn",
            json={
                "text": text,
                "thread_id": thread_id,
                "context_json": {"active_project_id": empty_project.id},
            },
        )
        assert response.status_code == 200
        assert response.json()["worker"] == "project_scope"

    intro = (store.get_project(empty_project.id).introduction or "").strip()
    assert len(intro) >= 40
    assert "robot" in intro.lower() or "sim" in intro.lower() or "warehouse" in intro.lower()
