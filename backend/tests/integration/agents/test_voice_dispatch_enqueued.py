import time

import pytest
from tests.colab_markers import LLM_AND_SCORER
from tests.sse_util import iter_sse_data

pytestmark = [pytest.mark.dock_turn_plane, *LLM_AND_SCORER]


def test_turn_dispatch_retrieval(client, project_scoped, voice_context_json):
    r = client.post(
        "/api/conversation/turn/stream",
        json={
            "text": "What relates to grasping?",
            "thread_id": "voice-dispatch",
            "context_json": {
                **voice_context_json,
                "active_project_id": project_scoped.id,
                "project_id": project_scoped.id,
            },
        },
    )
    assert r.status_code == 200
    end = None
    for chunk in iter_sse_data(r):
        if chunk.get("type") == "turn_end":
            end = chunk
    assert end is not None
    assert end.get("dispatched") is True
    assert end.get("job_id")
    deadline = time.monotonic() + 120.0
    from app.agents.jobs import job_runtime

    job = None
    while time.monotonic() < deadline:
        job = job_runtime.get_job(end["job_id"])
        if job and job.get("status") in ("done", "error"):
            break
        time.sleep(0.1)
    assert job is not None
    assert job.get("status") == "done"
