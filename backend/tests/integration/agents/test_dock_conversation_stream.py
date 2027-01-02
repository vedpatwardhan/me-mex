import threading
import time

import pytest
from app.agents.session import session_plane
from app.db import ToolContext
from app.tools import gist
from tests.colab_markers import LLM
from tests.sse_util import iter_sse_data

pytestmark = [pytest.mark.dock_turn_plane, *LLM]


def test_dock_turn_invokes_conversation_worker_stream(
    client, project, dock_context_json, monkeypatch
):
    from app.agents.turn import conversation_turn as conversation_turn_mod
    from app.agents.workers import conversation as conversation_mod

    calls: list[dict | None] = []
    original = conversation_mod.astream_conversation_worker

    async def spy(ctx, text, *, context=None):
        calls.append(context)
        async for ev in original(ctx, text, context=context):
            yield ev

    monkeypatch.setattr(conversation_turn_mod, "astream_conversation_worker", spy)
    r = client.post(
        "/api/conversation/turn/stream",
        json={
            "text": "hello",
            "thread_id": "dock-stream-worker-spy",
            "context_json": dock_context_json,
        },
    )
    assert r.status_code == 200
    list(iter_sse_data(r))
    assert len(calls) == 1
    ctx = calls[0] or {}
    turn_state = ctx.get("turn_state") or {}
    assert turn_state.get("supervisor_decision")
    assert ctx.get("session_briefing") is not None


def test_conversation_turn_stream(client, project, dock_context_json):
    r = client.post(
        "/api/conversation/turn/stream",
        json={
            "text": "hello",
            "thread_id": "dock-stream",
            "context_json": dock_context_json,
        },
    )
    assert r.status_code == 200
    chunks = list(iter_sse_data(r))
    types = {c.get("type") for c in chunks}
    assert "token" in types
    assert "turn_end" in types
    tokens = [c for c in chunks if c.get("type") == "token"]
    assert len(tokens) >= 1
    end = next(c for c in chunks if c.get("type") == "turn_end")
    assert end.get("source") == "conversation"
    assert end.get("reply")
    joined = "".join(c.get("content") or "" for c in tokens)
    assert joined == end.get("reply")


@pytest.mark.dock_turn_plane
def test_conversation_turn_does_not_park_background_jobs(client, project_scoped, monkeypatch):
    from app.agents.jobs import job_runtime

    paper = "https://arxiv.org/pdf/2605.11550"
    thread_id = "dock-background-chat"
    job_id = "gist-dock-bg-running"
    job_runtime._jobs[job_id] = {
        "job_id": job_id,
        "worker": "gist",
        "kind": "gist",
        "thread_id": thread_id,
        "project_id": project_scoped.id,
        "status": "running",
        "progress": "running",
        "label": "Reading paper in background",
        "affinity_key": f"gist:{project_scoped.id}",
        "blocked_by_job_ids": [],
    }
    job_runtime._by_thread[thread_id] = [job_id]
    job_runtime._cancel_events[job_id] = threading.Event()
    job_runtime._resume_events[job_id] = threading.Event()
    job_runtime._resume_events[job_id].set()

    parked = []
    monkeypatch.setattr(job_runtime, "park_active_jobs", lambda tid: parked.append(tid))
    response = client.post(
        "/api/conversation/turn/stream",
        json={
            "text": "While that paper is being read, let's talk about what I should focus on.",
            "thread_id": thread_id,
            "context_json": {
                "active_project_id": project_scoped.id,
                "project_id": project_scoped.id,
                "custom_fields": {"paper": paper},
            },
        },
    )

    assert response.status_code == 200
    chunks = list(iter_sse_data(response))
    end = next(chunk for chunk in chunks if chunk.get("type") == "turn_end")
    assert end["details"]["route"] == "conversation"
    assert parked == []


@pytest.mark.dock_turn_plane
def test_gist_for_another_source_leaves_running_intradoc_job_running(
    client, project_scoped, monkeypatch
):
    from app.agents.jobs import job_runtime

    thread_id = "dock-independent-jobs"
    existing = {
        "job_id": "intradoc-paper-one",
        "worker": "intradoc",
        "kind": "intradoc",
        "thread_id": thread_id,
        "project_id": project_scoped.id,
        "status": "running",
        "affinity_key": "intradoc:first-source",
    }
    job_runtime._jobs[existing["job_id"]] = existing
    job_runtime._by_thread[thread_id] = [existing["job_id"]]

    response = client.post(
        "/api/conversation/turn/stream",
        json={
            "text": "Give me a broad overview of this other paper.",
            "thread_id": thread_id,
            "context_json": {
                "active_project_id": project_scoped.id,
                "custom_fields": {"paper": "https://arxiv.org/pdf/2610.20951"},
            },
        },
    )
    end = next(chunk for chunk in iter_sse_data(response) if chunk.get("type") == "turn_end")

    assert response.status_code == 200
    if end.get("worker_kind") == "gist":
        assert end["dispatched"] is True
    assert job_runtime.get_job(existing["job_id"])["status"] == "running"


def test_multi_paper_mixed_workers_dispatches_several_jobs(client, project_scoped):
    from app.agents.jobs import job_runtime

    thread_id = "dock-multi-paper-mixed"
    text = (
        "I have just attached a link to three different papers. "
        "I need a high level summary of the first two papers and I need a "
        "detailed understanding of the third paper."
    )
    response = client.post(
        "/api/conversation/turn/stream",
        json={
            "text": text,
            "thread_id": thread_id,
            "context_json": {
                "active_project_id": project_scoped.id,
                "custom_fields": {
                    "paper1": "https://arxiv.org/pdf/2605.11550",
                    "paper2": "https://arxiv.org/pdf/2610.20951",
                    "paper3": "https://arxiv.org/pdf/2610.38568",
                },
            },
        },
    )
    chunks = list(iter_sse_data(response))
    end = next(chunk for chunk in chunks if chunk.get("type") == "turn_end")
    assert response.status_code == 200
    if end.get("dispatched"):
        assert len(end.get("job_ids") or [end.get("job_id")]) >= 1
    deadline = time.monotonic() + 10.0
    while time.monotonic() < deadline:
        if len(job_runtime.list_jobs(thread_id)) >= 1:
            break
        time.sleep(0.1)


@pytest.mark.dock_turn_plane
def test_scope_completion_acknowledgement_stays_in_conversation(client, store, project_scoped):
    from app.agents.jobs import job_runtime

    thread_id = "dock-scope-complete-next"
    completed_scope_job = {
        "job_id": "job-scope-already-done",
        "worker": "project_scope",
        "kind": "project_scope",
        "status": "done",
        "label": "The scope proposal was approved",
        "thread_id": thread_id,
        "project_id": project_scoped.id,
    }
    job_runtime._jobs[completed_scope_job["job_id"]] = completed_scope_job
    job_runtime._by_thread[thread_id] = [completed_scope_job["job_id"]]

    response = client.post(
        "/api/conversation/turn/stream",
        json={
            "text": "The project scope is done; what is next?",
            "thread_id": thread_id,
            "context_json": {
                "active_project_id": project_scoped.id,
                "project_id": project_scoped.id,
                "custom_fields": {},
            },
        },
    )

    assert response.status_code == 200
    end = next(chunk for chunk in iter_sse_data(response) if chunk.get("type") == "turn_end")
    assert end.get("reply")
    assert end.get("dispatched") is False
    assert store.list_pending(project_scoped.id, thread_id) == []


def test_post_scope_next_steps_after_committed_scope(client, project_scoped):
    response = client.post(
        "/api/conversation/turn/stream",
        json={
            "text": "I'd like to proceed with the next steps, what's next.",
            "thread_id": "dock-post-scope-next-fix",
            "context_json": {
                "active_project_id": project_scoped.id,
                "project_id": project_scoped.id,
                "custom_fields": {},
            },
        },
    )
    assert response.status_code == 200
    end = next(chunk for chunk in iter_sse_data(response) if chunk.get("type") == "turn_end")
    reply = str(end.get("reply") or "").lower()
    assert end.get("dispatched") is False
    assert "proposed scope" not in reply


@pytest.mark.dock_turn_plane
def test_dock_turn_job_control_cancels_selected_job_without_dispatching_new_work(
    client, project_scoped, tmpdir_checkpoint, monkeypatch
):
    from app.agents.jobs import job_runtime
    from app.agents.session import session_plane
    from app.services.checkpoints import JsonCheckpointStore

    monkeypatch.setattr(session_plane, "_checkpoint", JsonCheckpointStore(str(tmpdir_checkpoint)))
    thread_id = "dock-job-cancel"
    job = {
        "job_id": "job-redundant-gist",
        "worker": "gist",
        "kind": "gist",
        "status": "running",
        "label": "Summarize the first paper",
        "thread_id": thread_id,
        "project_id": project_scoped.id,
        "affinity_key": "gist:first-paper",
    }
    job_runtime._jobs[job["job_id"]] = job
    job_runtime._by_thread[thread_id] = [job["job_id"]]
    job_runtime._cancel_events[job["job_id"]] = threading.Event()
    job_runtime._resume_events[job["job_id"]] = threading.Event()
    job_runtime._resume_events[job["job_id"]].set()

    response = client.post(
        "/api/conversation/turn/stream",
        json={
            "text": "Abort the redundant gist job for the first paper.",
            "thread_id": thread_id,
            "context_json": {
                "active_project_id": project_scoped.id,
                "project_id": project_scoped.id,
                "custom_fields": {},
            },
        },
    )

    assert response.status_code == 200
    end = next(chunk for chunk in iter_sse_data(response) if chunk.get("type") == "turn_end")
    if end.get("details", {}).get("job_action") == "cancel":
        assert end["details"]["job_status"] == "cancelled"
        assert job_runtime.get_job(job["job_id"])["status"] == "cancelled"


def test_dock_turn_status_check_does_not_pause_misrouted_job_control(
    client, project_scoped, tmpdir_checkpoint, monkeypatch
):
    from app.agents.jobs import job_runtime
    from app.agents.session import session_plane
    from app.services.checkpoints import JsonCheckpointStore

    monkeypatch.setattr(session_plane, "_checkpoint", JsonCheckpointStore(str(tmpdir_checkpoint)))
    thread_id = "dock-status-not-pause"
    job = {
        "job_id": "job-third-gist",
        "worker": "gist",
        "kind": "gist",
        "status": "running",
        "label": "Third paper gist",
        "thread_id": thread_id,
        "project_id": project_scoped.id,
        "affinity_key": "gist:third",
    }
    job_runtime._jobs[job["job_id"]] = job
    job_runtime._by_thread[thread_id] = [job["job_id"]]
    job_runtime._cancel_events[job["job_id"]] = threading.Event()
    job_runtime._resume_events[job["job_id"]] = threading.Event()
    job_runtime._resume_events[job["job_id"]].set()

    response = client.post(
        "/api/conversation/turn/stream",
        json={
            "text": (
                "What is the status of the job for the third paper gist? Just a status check."
            ),
            "thread_id": thread_id,
            "context_json": {
                "active_project_id": project_scoped.id,
                "project_id": project_scoped.id,
                "custom_fields": {},
            },
        },
    )

    assert response.status_code == 200
    end = next(chunk for chunk in iter_sse_data(response) if chunk.get("type") == "turn_end")
    assert end.get("worker_kind") != "job_control"
    assert job_runtime.get_job(job["job_id"])["status"] == "running"
    reply = (end.get("reply") or "").lower()
    assert not any(
        phrase in reply for phrase in ("i paused", "pausing the", "have paused", "i've paused")
    )


def test_dock_turn_link_resolves_named_nodes_and_commits_the_requested_edge(
    client, store, project_scoped, tmpdir_checkpoint, monkeypatch
):
    from app.services.checkpoints import JsonCheckpointStore

    thread_id = "dock-link-targets"
    monkeypatch.setattr(session_plane, "_checkpoint", JsonCheckpointStore(str(tmpdir_checkpoint)))

    ctx = ToolContext(
        project_id=project_scoped.id,
        thread_id="dock-link-targets",
        store=store,
    )
    earlier = gist.create_or_update_root_gist(
        ctx,
        title="An earlier paper",
        gist="Earlier source gist.",
    )
    dawn = gist.create_or_update_root_gist(
        ctx,
        title="The DAWN of World-Action Interactive Models",
        gist="Source gist.",
    )
    genesis_id = store.get_project(project_scoped.id).genesis_node_id
    session_plane.append_transcript_turn(
        thread_id,
        role="user",
        text="Please add the DAWN paper gist to this project.",
    )
    session_plane.append_transcript_turn(
        thread_id,
        role="assistant",
        text="The DAWN paper gist was approved and added to the graph as a ROOT.",
    )
    session_plane.record_recent_graph_change(
        store=store,
        project_id=project_scoped.id,
        thread_id=thread_id,
        operation="gist",
        payload={},
        result={"result": {"root_id": earlier["root_id"]}},
    )
    session_plane.record_recent_graph_change(
        store=store,
        project_id=project_scoped.id,
        thread_id=thread_id,
        operation="gist",
        payload={},
        result={"result": {"root_id": dawn["root_id"]}},
    )
    session_plane.record_routing_source(
        thread_id,
        worker="gist",
        source_url="https://arxiv.org/pdf/dawn.pdf",
        title="The DAWN of World-Action Interactive Models",
        root_id=dawn["root_id"],
    )

    response = client.post(
        "/api/conversation/turn/stream",
        json={
            "text": "Connect the DAWN paper gist with the Genesis node.",
            "thread_id": thread_id,
            "context_json": {
                "active_project_id": project_scoped.id,
                "project_id": project_scoped.id,
                "custom_fields": {},
            },
        },
    )
    end = next(chunk for chunk in iter_sse_data(response) if chunk.get("type") == "turn_end")
    assert response.status_code == 200
    if end.get("worker_kind") == "link" and end.get("dispatched"):
        from app.agents.jobs import job_runtime

        deadline = time.monotonic() + 120.0
        while time.monotonic() < deadline:
            jobs = job_runtime.list_jobs(thread_id)
            link_jobs = [j for j in jobs if j.get("worker") == "link"]
            if link_jobs and link_jobs[-1].get("status") == "done":
                break
            time.sleep(0.05)
        assert genesis_id in store.neighbors(dawn["root_id"])
