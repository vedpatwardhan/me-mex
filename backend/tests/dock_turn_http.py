"""HTTP helpers for POST /api/conversation/turn/stream (production dock path)."""

from __future__ import annotations

import time
from typing import Any

from tests.sse_util import iter_sse_data


def dock_context(
    project_id: str,
    *,
    custom_fields: dict[str, Any] | None = None,
    extra: dict[str, Any] | None = None,
) -> dict[str, Any]:
    ctx: dict[str, Any] = {
        "active_project_id": project_id,
        "project_id": project_id,
    }
    if custom_fields:
        ctx["custom_fields"] = custom_fields
    if extra:
        ctx.update(extra)
    return ctx


def post_conversation_turn_stream(
    client,
    *,
    text: str,
    thread_id: str,
    project_id: str,
    custom_fields: dict[str, Any] | None = None,
    context_json: dict[str, Any] | None = None,
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    ctx = dock_context(project_id, custom_fields=custom_fields, extra=context_json)
    response = client.post(
        "/api/conversation/turn/stream",
        json={"text": text, "thread_id": thread_id, "context_json": ctx},
    )
    assert response.status_code == 200, getattr(response, "text", response.status_code)
    chunks = list(iter_sse_data(response))
    turn_end = next((c for c in chunks if c.get("type") == "turn_end"), None)
    assert turn_end is not None, chunks
    return turn_end, chunks


def wait_job_terminal(
    job_id: str,
    *,
    timeout_s: float = 120.0,
    poll_s: float = 0.1,
) -> dict[str, Any] | None:
    from app.agents.jobs import job_runtime

    deadline = time.monotonic() + timeout_s
    job: dict[str, Any] | None = None
    while time.monotonic() < deadline:
        job = job_runtime.get_job(job_id)
        if job and job.get("status") in ("done", "error", "cancelled"):
            return job
        time.sleep(poll_s)
    return job


def wait_project_scope_job(
    thread_id: str,
    *,
    timeout_s: float = 120.0,
) -> dict[str, Any]:
    """Return the latest terminal ``project_scope`` job for a dock thread."""
    from app.agents.jobs import job_runtime

    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        scope_jobs = [
            j for j in job_runtime.list_jobs(thread_id) if j.get("worker") == "project_scope"
        ]
        if scope_jobs:
            job = scope_jobs[-1]
            status = job.get("status")
            if status in ("done", "error", "cancelled"):
                return job
            jid = job.get("job_id")
            if jid:
                terminal = wait_job_terminal(
                    str(jid),
                    timeout_s=max(1.0, deadline - time.monotonic()),
                )
                if terminal and terminal.get("status") in ("done", "error", "cancelled"):
                    return terminal
        time.sleep(0.05)
    raise AssertionError(f"no terminal project_scope job for thread_id={thread_id!r}")


def scope_turn_committed(
    store,
    project_id: str,
    thread_id: str,
    turn_end: dict[str, Any],
    *,
    timeout_s: float = 120.0,
    min_intro_len: int = 40,
) -> dict[str, Any]:
    """Wait for async project_scope work and assert introduction was persisted."""
    job_id = turn_end.get("job_id")
    if job_id:
        job = wait_job_terminal(str(job_id), timeout_s=timeout_s)
    else:
        job = wait_project_scope_job(thread_id, timeout_s=timeout_s)
    assert job is not None and job.get("status") == "done", job
    output = job.get("output") or {}
    assert output.get("scope_committed") is True
    intro = (store.get_project(project_id).introduction or "").strip()
    assert len(intro) >= min_intro_len, intro
    return job


def reorg_preview_approval_id(
    store,
    project_id: str,
    thread_id: str,
    turn_end: dict[str, Any],
) -> str:
    """Resolve reorg preview approval after inline ``propose_reorg`` (often not on ``job_id``)."""
    details = turn_end.get("details") or {}
    aid = details.get("approval_id")
    if aid:
        return str(aid)
    for job in turn_end.get("jobs") or []:
        if job.get("status") != "awaiting_approval":
            continue
        aid = job.get("approval_id") or (job.get("output") or {}).get("approval_id")
        if aid:
            return str(aid)
    jid = turn_end.get("job_id")
    if jid:
        terminal = wait_job_terminal(str(jid), timeout_s=30.0)
        if terminal:
            aid = (terminal.get("output") or {}).get("approval_id") or terminal.get("approval_id")
            if aid:
                return str(aid)
    pending = [
        item for item in store.list_pending(project_id, thread_id) if item.approval_type == "reorg"
    ]
    if pending:
        return str(pending[-1].id)
    raise AssertionError(
        f"no reorg approval_id for project_id={project_id!r} thread_id={thread_id!r}; turn_end={turn_end!r}"
    )


def turn_had_graph_write(turn_end: dict[str, Any], *, timeout_s: float = 120.0) -> bool:
    if turn_end.get("graph_write"):
        return True
    job_id = turn_end.get("job_id")
    if not job_id:
        for jid in turn_end.get("job_ids") or []:
            job_id = jid
            break
    if not job_id:
        return False
    job = wait_job_terminal(str(job_id), timeout_s=timeout_s)
    if not job or job.get("status") != "done":
        return False
    output = job.get("output") or {}
    return bool(output.get("graph_write"))
