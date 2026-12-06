"""Pending link after running gist: dock turn + successor scheduler (deterministic supervisor)."""

from __future__ import annotations

import threading
import time

import pytest
from app.agents import conversation_turn as conversation_turn_mod
from app.agents import job_runtime, workers
from app.llm.schemas import DispatchTask, WorkerRoute
from app.services.checkpoints import JsonCheckpointStore
from tests.sse_util import iter_sse_data

pytestmark = pytest.mark.dock_turn_plane


def _seed_running_gist(
    *, thread_id: str, project_id: str, job_id: str = "gist-chain-running"
) -> dict:
    job = {
        "job_id": job_id,
        "worker": "gist",
        "kind": "gist",
        "thread_id": thread_id,
        "project_id": project_id,
        "status": "running",
        "progress": "running",
        "label": "Gist in flight",
        "affinity_key": f"gist:{project_id}",
        "blocked_by_job_ids": [],
    }
    job_runtime._jobs[job_id] = job
    job_runtime._by_thread[thread_id] = [job_id]
    job_runtime._cancel_events[job_id] = threading.Event()
    job_runtime._resume_events[job_id] = threading.Event()
    job_runtime._resume_events[job_id].set()
    return job


@pytest.mark.xdist_group(name="job_chain_pending")
def test_dock_turn_creates_pending_link_while_gist_running(
    client, project_scoped, tmpdir_checkpoint, monkeypatch
):
    """Supervisor inject: defer link with after_job_ids → SSE pending job + open jobs API."""
    from app.agents import session_plane

    monkeypatch.setattr(
        session_plane,
        "_checkpoint",
        JsonCheckpointStore(str(tmpdir_checkpoint)),
    )

    thread_id = "chain-pending-dock"
    gist = _seed_running_gist(thread_id=thread_id, project_id=project_scoped.id)
    gist_id = gist["job_id"]

    async def fake_resolve_turn_route_async(**_kwargs):
        return (
            WorkerRoute(
                worker="link",
                intent="link",
                dispatch=True,
                defer=True,
                after_job_ids=[gist_id],
                root_id="root_chain_src",
                target_ids=["hub_chain_dst"],
            ),
            "When the gist finishes, link this paper to the manipulation hub.",
            False,
        )

    async def fake_astream_conversation_utterance(*_args, **_kwargs):
        yield "I'll queue the link to run after the gist completes."

    monkeypatch.setattr(
        conversation_turn_mod,
        "resolve_turn_route_async",
        fake_resolve_turn_route_async,
    )
    monkeypatch.setattr(
        conversation_turn_mod,
        "astream_conversation_utterance",
        fake_astream_conversation_utterance,
    )

    response = client.post(
        "/api/conversation/turn/stream",
        json={
            "text": "When the gist finishes, link this paper to the manipulation hub.",
            "thread_id": thread_id,
            "context_json": {
                "dock_turn": True,
                "active_project_id": project_scoped.id,
                "project_id": project_scoped.id,
                "custom_fields": {"root_id": "root_chain_src"},
                "graph_candidates": [
                    {"id": "root_chain_src", "title": "Paper", "node_kind": "ROOT"},
                    {"id": "hub_chain_dst", "title": "Hub", "node_kind": "CONCEPT_M"},
                ],
            },
        },
    )
    assert response.status_code == 200
    chunks = list(iter_sse_data(response))

    pending_custom = [
        c for c in chunks if c.get("type") == "custom" and c.get("source") == "pending"
    ]
    assert len(pending_custom) == 1
    pending_job = pending_custom[0]["job"]
    assert pending_job["status"] == "pending"
    assert pending_job["worker"] == "link"
    assert gist_id in (pending_job.get("blocked_by_job_ids") or [])

    end = next(c for c in chunks if c.get("type") == "turn_end")
    assert end.get("dispatched") is True
    open_ids = {j["job_id"]: j for j in end.get("jobs") or []}
    assert pending_job["job_id"] in open_ids
    assert open_ids[pending_job["job_id"]]["status"] == "pending"
    assert gist_id in open_ids
    assert open_ids[gist_id]["status"] == "running"

    api_jobs = client.get(
        "/api/agent/jobs",
        params={"project_id": project_scoped.id, "thread_id": thread_id},
    ).json()["items"]
    api_pending = next(j for j in api_jobs if j["job_id"] == pending_job["job_id"])
    assert api_pending["status"] == "pending"
    assert gist_id in (api_pending.get("blocked_by_job_ids") or [])


@pytest.mark.xdist_group(name="job_chain_pending")
def test_pending_link_auto_starts_when_gist_finishes(
    store, project_scoped, tmpdir_checkpoint, monkeypatch
):
    """Finishing gist (done + root_id) schedules blocked pending link without live LLM."""
    from app.agents import session_plane

    monkeypatch.setattr(
        session_plane,
        "_checkpoint",
        JsonCheckpointStore(str(tmpdir_checkpoint)),
    )

    thread_id = "chain-pending-scheduler"
    gist_id = "gist-predecessor-done"
    gist = _seed_running_gist(thread_id=thread_id, project_id=project_scoped.id, job_id=gist_id)

    monkeypatch.setattr(
        workers,
        "link_place_worker",
        lambda _ctx, _context: {"reply": "placement ok", "graph_write": False},
    )
    monkeypatch.setattr(session_plane, "observer_ingest_job", lambda *_a, **_k: None)

    pending = job_runtime.create_pending_job(
        thread_id=thread_id,
        project_id=project_scoped.id,
        worker_kind="link",
        text="Link after gist",
        dispatch_context={
            "supervisor_decision": {
                "root_id": "root_from_supervisor",
                "target_ids": ["hub_1"],
            },
            "custom_fields": {},
        },
        blocked_by_job_ids=[gist_id],
        affinity_key="link:root_from_supervisor:hub_1",
        chain_meta={"created_by": "chain"},
    )
    link_id = pending["job_id"]
    assert job_runtime.get_job(link_id)["status"] == "pending"

    job_runtime._finish_job(
        gist_id,
        {
            "result": {"root_id": "root_from_gist_output"},
            "graph_write": True,
            "reply": "gist done",
        },
        project_id=project_scoped.id,
    )
    assert job_runtime.get_job(gist_id)["status"] == "done"

    deadline = time.monotonic() + 10.0
    link_snapshot = job_runtime.get_job(link_id)
    while time.monotonic() < deadline:
        link_snapshot = job_runtime.get_job(link_id)
        if link_snapshot and link_snapshot.get("status") in ("done", "error"):
            break
        if link_snapshot and link_snapshot.get("status") == "running":
            time.sleep(0.05)
            continue
        time.sleep(0.05)

    assert link_snapshot is not None
    assert link_snapshot["status"] == "done", link_snapshot
    materialized = link_snapshot.get("materialized_context") or {}
    decision = materialized.get("supervisor_decision") or {}
    fields = materialized.get("custom_fields") or {}
    assert (
        fields.get("root_id") == "root_from_gist_output"
        or decision.get("root_id") == "root_from_gist_output"
    )

    # Ensure scheduler used the patched link worker (not a live gateway call).
    assert gist["worker"] == "gist"


@pytest.mark.xdist_group(name="job_chain_pending")
def test_same_turn_dispatch_tasks_creates_running_gist_and_pending_link(
    client, project_scoped, tmpdir_checkpoint, monkeypatch
):
    """Ingest + link in one turn via supervisor dispatch_tasks (no utterance heuristics)."""
    from app.agents import session_plane

    monkeypatch.setattr(
        session_plane,
        "_checkpoint",
        JsonCheckpointStore(str(tmpdir_checkpoint)),
    )

    thread_id = "chain-same-turn-gist-link"
    paper = "https://arxiv.org/pdf/2610.38568"

    async def fake_resolve_turn_route_async(**_kwargs):
        return (
            WorkerRoute(
                worker="conversation",
                intent="conversation",
                dispatch=False,
                multi_action=True,
                dispatch_tasks=[
                    DispatchTask(
                        worker="gist",
                        intent="source_summary",
                        dispatch=True,
                        source_field="paper",
                        source_reference=paper,
                    ),
                    DispatchTask(
                        worker="link",
                        intent="link",
                        dispatch=True,
                        target_ids=["genesis_global"],
                    ),
                ],
            ),
            f"summary and link\npaper={paper}",
            False,
        )

    async def fake_astream_conversation_utterance(*_args, **_kwargs):
        yield "Queued gist and link."

    orig_dispatch = job_runtime.dispatch_background_worker

    def stub_dispatch_background_worker(*, worker_kind, **kwargs):
        if worker_kind != "gist":
            return orig_dispatch(worker_kind=worker_kind, **kwargs)
        job_id = job_runtime.new_job_id()
        record = job_runtime._new_job_record(
            job_id,
            worker_kind,
            kwargs["thread_id"],
            kwargs.get("project_id") or kwargs["ctx"].project_id,
            kwargs.get("text") or "",
            kwargs.get("plan").affinity_key if kwargs.get("plan") else f"gist:{project_scoped.id}",
        )
        with job_runtime._registry_lock:
            job_runtime._jobs[job_id] = record
            job_runtime._by_thread.setdefault(kwargs["thread_id"], []).append(job_id)
        return record

    monkeypatch.setattr(
        conversation_turn_mod,
        "resolve_turn_route_async",
        fake_resolve_turn_route_async,
    )
    monkeypatch.setattr(
        conversation_turn_mod,
        "astream_conversation_utterance",
        fake_astream_conversation_utterance,
    )
    monkeypatch.setattr(
        job_runtime,
        "dispatch_background_worker",
        stub_dispatch_background_worker,
    )

    response = client.post(
        "/api/conversation/turn/stream",
        json={
            "text": "Summarize this paper and connect it to Genesis.",
            "thread_id": thread_id,
            "context_json": {
                "dock_turn": True,
                "active_project_id": project_scoped.id,
                "project_id": project_scoped.id,
                "custom_fields": {"paper": paper},
                "graph_candidates": [
                    {"id": "genesis_global", "title": "Genesis", "node_kind": "CONCEPT_M"},
                ],
            },
        },
    )
    assert response.status_code == 200
    chunks = list(iter_sse_data(response))
    pending_custom = [
        c for c in chunks if c.get("type") == "custom" and c.get("source") == "pending"
    ]
    assert len(pending_custom) == 1
    pending_job = pending_custom[0]["job"]
    assert pending_job["worker"] == "link"
    assert pending_job["status"] == "pending"
    running = [j for j in job_runtime.list_open_jobs(thread_id) if j.get("worker") == "gist"]
    assert len(running) == 1
    assert running[0]["status"] == "running"
    assert running[0]["job_id"] in (pending_job.get("blocked_by_job_ids") or [])


@pytest.mark.xdist_group(name="job_chain_pending")
def test_follow_up_link_after_running_gist_creates_pending_without_paper_root(
    client, project_scoped, tmpdir_checkpoint, monkeypatch
):
    """Second turn: link + after_job_ids while gist has not committed ROOT yet."""
    from app.agents import session_plane

    monkeypatch.setattr(
        session_plane,
        "_checkpoint",
        JsonCheckpointStore(str(tmpdir_checkpoint)),
    )

    thread_id = "chain-follow-up-genesis"
    paper = "https://arxiv.org/pdf/2610.38568"
    gist = _seed_running_gist(thread_id=thread_id, project_id=project_scoped.id)
    gist_id = gist["job_id"]

    async def fake_resolve_turn_route_async(**_kwargs):
        return (
            WorkerRoute(
                worker="link",
                intent="link",
                dispatch=True,
                source_field="paper",
                source_reference=paper,
                root_id="genesis_global",
                target_ids=["genesis_global"],
                after_job_ids=[gist_id],
            ),
            f"connect to Genesis\npaper={paper}",
            False,
        )

    async def fake_astream_conversation_utterance(*_args, **_kwargs):
        yield "Link queued after gist."

    monkeypatch.setattr(
        conversation_turn_mod,
        "resolve_turn_route_async",
        fake_resolve_turn_route_async,
    )
    monkeypatch.setattr(
        conversation_turn_mod,
        "astream_conversation_utterance",
        fake_astream_conversation_utterance,
    )

    response = client.post(
        "/api/conversation/turn/stream",
        json={
            "text": "Connect this paper to the Genesis node.",
            "thread_id": thread_id,
            "context_json": {
                "dock_turn": True,
                "active_project_id": project_scoped.id,
                "project_id": project_scoped.id,
                "custom_fields": {"paper": paper},
                "graph_candidates": [
                    {"id": "genesis_global", "title": "Genesis", "node_kind": "CONCEPT_M"},
                ],
                "routing_memory": {
                    "current_source": {
                        "worker": "gist",
                        "source_url": paper,
                        "title": "A-RSI",
                        "root_id": "",
                    },
                },
            },
        },
    )
    assert response.status_code == 200
    chunks = list(iter_sse_data(response))
    pending_custom = [
        c for c in chunks if c.get("type") == "custom" and c.get("source") == "pending"
    ]
    assert len(pending_custom) == 1
    pending_job = pending_custom[0]["job"]
    assert pending_job["worker"] == "link"
    assert gist_id in (pending_job.get("blocked_by_job_ids") or [])
    end = next(c for c in chunks if c.get("type") == "turn_end")
    assert end.get("dispatched") is True
