"""Pending link scheduler: gist done → materialize context → link runs (no routing stub)."""

from __future__ import annotations

import threading
import time

from app.agents.jobs import job_runtime
from app.agents.session import session_plane
from app.services.checkpoints import JsonCheckpointStore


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


def test_pending_link_auto_starts_when_gist_finishes(
    store,
    project_scoped,
    robotics_seed_graph,
    tmpdir_checkpoint,
    monkeypatch,
):
    """Finishing gist (done + root_id) schedules blocked pending link without routing stubs."""
    monkeypatch.setattr(
        session_plane,
        "_checkpoint",
        JsonCheckpointStore(str(tmpdir_checkpoint)),
    )
    monkeypatch.setattr(session_plane, "observer_ingest_job", lambda *_a, **_k: None)

    thread_id = "chain-pending-scheduler"
    gist_id = "gist-predecessor-done"
    root_id = robotics_seed_graph["root_id"]
    hub_id = robotics_seed_graph["hub_id"]
    _seed_running_gist(thread_id=thread_id, project_id=project_scoped.id, job_id=gist_id)

    pending = job_runtime.create_pending_job(
        thread_id=thread_id,
        project_id=project_scoped.id,
        worker_kind="link",
        text="Link after gist",
        dispatch_context={
            "supervisor_decision": {
                "root_id": root_id,
                "target_ids": [hub_id],
            },
            "custom_fields": {},
        },
        blocked_by_job_ids=[gist_id],
        affinity_key=f"link:{root_id}:{hub_id}",
        chain_meta={"created_by": "chain"},
    )
    link_id = pending["job_id"]
    assert job_runtime.get_job(link_id)["status"] == "pending"

    job_runtime._finish_job(
        gist_id,
        {
            "result": {"root_id": root_id},
            "graph_write": True,
            "reply": "gist done",
        },
        project_id=project_scoped.id,
    )
    assert job_runtime.get_job(gist_id)["status"] == "done"

    deadline = time.monotonic() + 15.0
    link_snapshot = job_runtime.get_job(link_id)
    while time.monotonic() < deadline:
        link_snapshot = job_runtime.get_job(link_id)
        if link_snapshot and link_snapshot.get("status") in ("done", "error"):
            break
        time.sleep(0.05)

    assert link_snapshot is not None
    assert link_snapshot["status"] == "done", link_snapshot
    materialized = link_snapshot.get("materialized_context") or {}
    decision = materialized.get("supervisor_decision") or {}
    fields = materialized.get("custom_fields") or {}
    assert fields.get("root_id") == root_id or decision.get("root_id") == root_id

    edges = [
        e for e in store.list_edges(project_scoped.id) if root_id in {e.source_id, e.target_id}
    ]
    assert edges, "link_place_worker should write an edge between root and hub"


def test_pending_link_auto_starts_when_intradoc_finishes(
    store,
    project_scoped,
    robotics_seed_graph,
    tmpdir_checkpoint,
    monkeypatch,
):
    """Finishing intradoc (done + root_id) schedules blocked pending link."""
    monkeypatch.setattr(
        session_plane,
        "_checkpoint",
        JsonCheckpointStore(str(tmpdir_checkpoint)),
    )
    monkeypatch.setattr(session_plane, "observer_ingest_job", lambda *_a, **_k: None)

    thread_id = "chain-intradoc-scheduler"
    intra_id = "intradoc-predecessor-done"
    root_id = robotics_seed_graph["root_id"]
    hub_id = robotics_seed_graph["hub_id"]
    job = {
        "job_id": intra_id,
        "worker": "intradoc",
        "kind": "intradoc",
        "thread_id": thread_id,
        "project_id": project_scoped.id,
        "status": "running",
        "progress": "running",
        "label": "Intradoc in flight",
        "affinity_key": f"intradoc:{project_scoped.id}",
        "blocked_by_job_ids": [],
    }
    job_runtime._jobs[intra_id] = job
    job_runtime._by_thread[thread_id] = [intra_id]
    job_runtime._cancel_events[intra_id] = threading.Event()
    job_runtime._resume_events[intra_id] = threading.Event()
    job_runtime._resume_events[intra_id].set()

    pending = job_runtime.create_pending_job(
        thread_id=thread_id,
        project_id=project_scoped.id,
        worker_kind="link",
        text="Link after intradoc",
        dispatch_context={
            "supervisor_decision": {"target_ids": [hub_id]},
            "custom_fields": {},
        },
        blocked_by_job_ids=[intra_id],
        affinity_key=f"link:{root_id}:{hub_id}",
        chain_meta={"created_by": "chain"},
    )
    link_id = pending["job_id"]
    job_runtime._finish_job(
        intra_id,
        {"result": {"root_id": root_id}, "graph_write": True, "reply": "intradoc done"},
        project_id=project_scoped.id,
    )
    deadline = time.monotonic() + 15.0
    link_snapshot = job_runtime.get_job(link_id)
    while time.monotonic() < deadline:
        link_snapshot = job_runtime.get_job(link_id)
        if link_snapshot and link_snapshot.get("status") in ("done", "error", "running"):
            break
        time.sleep(0.05)
    assert link_snapshot is not None
    assert link_snapshot["status"] != "pending"
