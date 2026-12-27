from uuid import uuid4

import pytest
from tests.colab_markers import LLM
from tests.dock_turn_http import post_conversation_turn_stream, scope_turn_committed

pytestmark = [pytest.mark.dock_turn_plane, *LLM]


def test_empty_scope_forces_project_scope_worker(client, store, empty_project):
    end, _ = post_conversation_turn_stream(
        client,
        text="Robotics manipulation and sim-to-real for warehouse picking.",
        thread_id="p1-gate",
        project_id=empty_project.id,
        custom_fields={"force_project_scope": True},
    )
    if end.get("worker_kind") != "project_scope":
        assert (end.get("details") or {}).get("route") == "project_scope"
    scope_turn_committed(store, empty_project.id, "p1-gate", end, timeout_s=180.0)
    roots = [n for n in store.list_nodes(empty_project.id) if n.node_kind.value == "ROOT"]
    assert not roots


def test_save_scope(client, store, project):
    end, _ = post_conversation_turn_stream(
        client,
        text="save scope: Robotics manipulation and sim-to-real transfer.",
        thread_id="p1",
        project_id=project.id,
        custom_fields={},
    )
    scope_turn_committed(store, project.id, "p1", end)
    assert "manipulation" in store.get_project(project.id).introduction


def test_save_scope_proposes_without_force(client, store, project):
    end, _ = post_conversation_turn_stream(
        client,
        text="save scope: Robotics manipulation and sim-to-real transfer.",
        thread_id="p1-propose",
        project_id=project.id,
    )
    scope_turn_committed(store, project.id, "p1-propose", end)
    intro = (store.get_project(project.id).introduction or "").strip()
    assert "manipulation" in intro.lower() or "sim" in intro.lower()


def test_scope_turn_auto_commits(client, store, project):
    end, _ = post_conversation_turn_stream(
        client,
        text=(
            "save scope: Warehouse pick-and-place with sim-to-real gaps "
            "for durable manipulation policies."
        ),
        thread_id="p1-approve",
        project_id=project.id,
    )
    scope_turn_committed(store, project.id, "p1-approve", end)
    intro = (store.get_project(project.id).introduction or "").lower()
    assert "sim" in intro or "warehouse" in intro


def test_scope_proposal_summarizes_and_revises_conversation(client, empty_project, store):
    thread_id = f"p1-revisable-summary-{uuid4().hex}"
    for text in (
        "My project scope is robotic manipulation for warehouse picking.",
        "save scope: My project scope is focused on sim-to-real transfer robustness for manipulation.",
    ):
        end, _ = post_conversation_turn_stream(
            client,
            text=text,
            thread_id=thread_id,
            project_id=empty_project.id,
        )
        scope_turn_committed(
            store, empty_project.id, thread_id, end, min_intro_len=20, timeout_s=180.0
        )

    intro = (store.get_project(empty_project.id).introduction or "").strip()
    assert len(intro) >= 40
    assert "robot" in intro.lower() or "sim" in intro.lower() or "warehouse" in intro.lower()
