"""Live dock tests for the Genesis + gist chaining session (default_20261206_194330_0677)."""

from __future__ import annotations

import threading

import pytest
from app.agents import job_runtime
from app.config import settings
from tests.sse_util import iter_sse_data

pytestmark = [
    pytest.mark.live_llm,
    pytest.mark.xdist_group(name="live_llm"),
    pytest.mark.dock_turn_plane,
]

# Utterances and paper from live trace 05 / 07 (same voice session).
PAPER = "https://arxiv.org/pdf/2610.38568"
FIRST_TURN_TEXT = (
    "I have just shared a link for a paper that I am interested in. "
    "Provide me with a high level summary of this paper and also get it connected to the Genesis node."
)
SECOND_TURN_TEXT = (
    "You remember that after you get the high level summary, you are supposed to "
    "connect that node to the Genesis node."
)


def _skip_unless_live():
    if settings.CHAT_LLM_MODE != "live":
        pytest.skip("CHAT_LLM_MODE is not live (set in backend/.env.test)")
    if not settings.colab_inference_configured:
        pytest.skip("COLAB_INFERENCE_BASE_URL is not set in backend/.env.test")


def _genesis_graph_ctx(project_id: str, **extra) -> dict:
    return {
        "dock_turn": True,
        "active_project_id": project_id,
        "project_id": project_id,
        "custom_fields": {"paper": PAPER},
        "graph_candidates": [
            {"id": "genesis_global", "title": "Genesis", "node_kind": "CONCEPT_M"},
        ],
        **extra,
    }


def _dock_turn_body(*, text: str, thread_id: str, project_id: str, **ctx_extra) -> dict:
    return {
        "text": f"{text}\npaper={PAPER}",
        "thread_id": thread_id,
        "context_json": _genesis_graph_ctx(project_id, **ctx_extra),
    }


def _seed_running_gist(
    *,
    thread_id: str,
    project_id: str,
    job_id: str = "gist-chain-running",
    label: str | None = None,
) -> dict:
    job = {
        "job_id": job_id,
        "worker": "gist",
        "kind": "gist",
        "thread_id": thread_id,
        "project_id": project_id,
        "status": "running",
        "progress": "running",
        "label": label or FIRST_TURN_TEXT[:80],
        "affinity_key": f"gist:{project_id}",
        "blocked_by_job_ids": [],
    }
    job_runtime._jobs[job_id] = job
    job_runtime._by_thread[thread_id] = [job_id]
    job_runtime._cancel_events[job_id] = threading.Event()
    job_runtime._resume_events[job_id] = threading.Event()
    job_runtime._resume_events[job_id].set()
    return job


def _assert_running_gist_and_pending_link(
    thread_id: str,
    chunks: list[dict],
    *,
    scenario: str,
) -> tuple[dict, dict]:
    """Same contract as the failed prod session: gist running + link pending on gist."""
    open_jobs = job_runtime.list_open_jobs(thread_id)
    retrieval_jobs = [j for j in open_jobs if j.get("worker") == "retrieval"]
    assert not retrieval_jobs, (
        f"{scenario}: must not dispatch retrieval instead of a pending link; open_jobs={open_jobs}"
    )

    pending_custom = [
        c for c in chunks if c.get("type") == "custom" and c.get("source") == "pending"
    ]
    assert len(pending_custom) == 1, (
        f"{scenario}: expected exactly one pending link on SSE; "
        f"pending_custom={pending_custom}; all_chunks={chunks}"
    )
    pending_job = pending_custom[0]["job"]
    assert pending_job["worker"] == "link", pending_job
    assert pending_job["status"] == "pending", pending_job

    running_gists = [
        j for j in open_jobs if j.get("worker") == "gist" and j.get("status") == "running"
    ]
    assert len(running_gists) == 1, (
        f"{scenario}: expected exactly one running gist; open_jobs={open_jobs}"
    )
    gist_job = running_gists[0]
    blocked = pending_job.get("blocked_by_job_ids") or []
    assert gist_job["job_id"] in blocked, (
        f"{scenario}: pending link must be blocked by the running gist; "
        f"pending={pending_job}; gist_id={gist_job['job_id']}"
    )

    end = next(c for c in chunks if c.get("type") == "turn_end")
    assert end.get("dispatched") is True, end
    open_ids = {j["job_id"]: j for j in end.get("jobs") or []}
    assert pending_job["job_id"] in open_ids, end
    assert gist_job["job_id"] in open_ids, end
    assert open_ids[pending_job["job_id"]]["status"] == "pending"
    assert open_ids[gist_job["job_id"]]["status"] == "running"

    return gist_job, pending_job


@pytest.mark.live_llm
def test_live_first_turn_summary_and_genesis_creates_gist_plus_pending_link(client, project_scoped):
    """Turn 1 (trace 05): high-level summary + connect to Genesis → gist running + pending link."""
    _skip_unless_live()
    thread_id = "live-chain-turn1-genesis"
    response = client.post(
        "/api/conversation/turn/stream",
        json=_dock_turn_body(
            text=FIRST_TURN_TEXT,
            thread_id=thread_id,
            project_id=project_scoped.id,
        ),
    )
    assert response.status_code == 200
    chunks = list(iter_sse_data(response))
    gist_job, pending_job = _assert_running_gist_and_pending_link(
        thread_id, chunks, scenario="first_turn_summary_and_genesis"
    )

    api_jobs = client.get(
        "/api/agent/jobs",
        params={"project_id": project_scoped.id, "thread_id": thread_id},
    ).json()["items"]
    api_pending = next(j for j in api_jobs if j["job_id"] == pending_job["job_id"])
    assert api_pending["status"] == "pending"
    assert gist_job["job_id"] in (api_pending.get("blocked_by_job_ids") or [])


@pytest.mark.live_llm
def test_live_second_turn_reminder_while_gist_running_creates_pending_link(client, project_scoped):
    """Turn 2 (trace 07): remind to connect to Genesis while gist runs → pending link, not retrieval."""
    _skip_unless_live()
    thread_id = "live-chain-turn2-genesis-reminder"
    gist_id = "job_80eb2bd3389a"
    _seed_running_gist(
        thread_id=thread_id,
        project_id=project_scoped.id,
        job_id=gist_id,
        label=FIRST_TURN_TEXT[:80],
    )

    response = client.post(
        "/api/conversation/turn/stream",
        json=_dock_turn_body(
            text=SECOND_TURN_TEXT,
            thread_id=thread_id,
            project_id=project_scoped.id,
            routing_memory={
                "current_source": {
                    "worker": "gist",
                    "source_url": PAPER,
                    "title": "",
                    "root_id": "",
                },
            },
        ),
    )
    assert response.status_code == 200
    chunks = list(iter_sse_data(response))
    gist_job, pending_job = _assert_running_gist_and_pending_link(
        thread_id, chunks, scenario="second_turn_genesis_reminder"
    )
    assert gist_job["job_id"] == gist_id
    assert gist_id in (pending_job.get("blocked_by_job_ids") or [])
