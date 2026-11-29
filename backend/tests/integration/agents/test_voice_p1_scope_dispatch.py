import time
from uuid import uuid4

import pytest
from tests.sse_util import iter_sse_data

pytestmark = pytest.mark.dock_turn_plane


def test_empty_scope_dispatches_project_scope_job(client, empty_project):
    ctx = {
        "dock_turn": True,
        "active_project_id": empty_project.id,
        "project_id": empty_project.id,
    }
    r = client.post(
        "/api/conversation/turn/stream",
        json={
            "text": "Robotics manipulation and sim-to-real for warehouse picking.",
            "thread_id": "voice-p1",
            "context_json": ctx,
        },
    )
    assert r.status_code == 200
    chunks = list(iter_sse_data(r))
    end = next(c for c in chunks if c.get("type") == "turn_end")
    assert end.get("dispatched") is True
    assert end.get("worker_kind") == "project_scope"
    time.sleep(2.0)


def test_substantive_scope_turn_auto_commits_without_define_scope_command(
    client,
    empty_project,
):
    thread_id = f"voice-scope-first-turn-{uuid4().hex}"
    response = client.post(
        "/api/conversation/turn/stream",
        json={
            "text": (
                "My project studies recursive self-improvement in AI, including how systems "
                "could improve their algorithms and infrastructure."
            ),
            "thread_id": thread_id,
            "context_json": {
                "dock_turn": True,
                "active_project_id": empty_project.id,
                "project_id": empty_project.id,
            },
        },
    )
    chunks = list(iter_sse_data(response))
    end = next(chunk for chunk in chunks if chunk.get("type") == "turn_end")

    assert response.status_code == 200
    assert end["worker_kind"] == "project_scope"
    assert end["dispatched"] is True

    deadline = time.monotonic() + 120.0
    jobs = []
    while time.monotonic() < deadline:
        jobs = client.get(
            "/api/agent/jobs",
            params={"project_id": empty_project.id, "thread_id": thread_id},
        ).json()["items"]
        scope_jobs = [j for j in jobs if j.get("worker") == "project_scope"]
        if scope_jobs and scope_jobs[0].get("status") == "done":
            break
        time.sleep(0.05)
    assert jobs
    scope_job = next(j for j in jobs if j.get("worker") == "project_scope")
    assert scope_job["status"] == "done"
    assert scope_job["output"].get("scope_committed") is True
    refreshed = client.get(f"/api/projects/{empty_project.id}")
    intro = (refreshed.json().get("introduction") or "").strip()
    assert len(intro) >= 80
