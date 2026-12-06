import re
import threading
import time

import pytest
from app.agents import job_runtime, session_plane
from tests.sse_util import iter_sse_data

_FORBIDDEN = re.compile(r"predictive world model|arxiv\.org|2605\.11550", re.IGNORECASE)

pytestmark = [
    pytest.mark.dock_turn_plane,
    pytest.mark.live_llm,
    pytest.mark.xdist_group(name="live_llm"),
]


def test_dock_turn_source_gist_holds_then_creates_reviewable_root_proposal(
    client, store, project_scoped, voice_context_json, monkeypatch
):
    events = []
    followup_ready = threading.Event()

    monkeypatch.setattr(
        "app.tools.fetch.fetch_normalized_text",
        lambda _ctx, url: {
            "text": "# Paper from May 2026\n\nActual source methods and results.",
            "content_hash": "source-hash",
            "url": url,
            "status": "SUCCESS",
        },
    )

    def publish(_thread_id, event):
        events.append(event)
        if event.get("type") == "assistant_followup":
            followup_ready.set()

    monkeypatch.setattr(session_plane, "publish_session_event", publish)
    context = {
        **voice_context_json,
        "active_project_id": project_scoped.id,
        "project_id": project_scoped.id,
        "custom_fields": {"paper": "https://arxiv.org/abs/2605.11550"},
    }
    thread_id = "voice-source-gist-flow"
    response = client.post(
        "/api/conversation/turn/stream",
        json={
            "text": "Give me a short summary of this paper.",
            "thread_id": thread_id,
            "context_json": context,
        },
    )
    chunks = list(iter_sse_data(response))
    end = next(chunk for chunk in chunks if chunk.get("type") == "turn_end")

    assert response.status_code == 200
    assert end.get("worker_kind") == "gist"
    assert end["dispatched"] is True
    interim = (end["reply"] or "").lower()
    assert any(word in interim for word in ("dock", "background", "graph", "queue"))
    assert not _FORBIDDEN.search(end["reply"])
    deadline = time.monotonic() + 180.0
    while time.monotonic() < deadline:
        if followup_ready.is_set():
            break
        gist_rows = [row for row in job_runtime.list_jobs(thread_id) if row.get("worker") == "gist"]
        if gist_rows and gist_rows[0].get("status") in ("done", "error"):
            break
        time.sleep(0.25)
    assert followup_ready.is_set() or any(
        row.get("status") == "done"
        for row in job_runtime.list_jobs(thread_id)
        if row.get("worker") == "gist"
    ), "gist job did not finish and no assistant_followup event"
    if followup_ready.is_set():
        followup = next(event for event in events if event.get("type") == "assistant_followup")
        assert "canvas" in followup["text"].lower() or "graph" in followup["text"].lower()
        assert not _FORBIDDEN.search(followup["text"])
    approvals = client.get(
        "/api/agent/approvals",
        params={"project_id": project_scoped.id, "thread_id": thread_id},
    ).json()["items"]
    assert not any(item.get("approval_type") == "gist_root" for item in approvals)

    gist_job = next(job for job in job_runtime.list_jobs(thread_id) if job["worker"] == "gist")
    assert gist_job["status"] == "done"
    root_id = gist_job["output"]["result"]["root_id"]
    root = store.get_node(root_id)
    assert root.description == gist_job["output"]["source_summary"]
    assert root.source_uri == "https://arxiv.org/pdf/2605.11550"
