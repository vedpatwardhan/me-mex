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
        "dock_turn": True,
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
    from app.agents import job_runtime

    deadline = time.monotonic() + timeout_s
    job: dict[str, Any] | None = None
    while time.monotonic() < deadline:
        job = job_runtime.get_job(job_id)
        if job and job.get("status") in ("done", "error", "cancelled"):
            return job
        time.sleep(poll_s)
    return job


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
