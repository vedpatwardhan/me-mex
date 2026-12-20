"""Shared utterance facts for job-status conversation turns."""

from __future__ import annotations

from typing import Any

from app.agents.jobs import job_runtime
from app.llm.schemas import WorkerRoute

_OPEN_JOB_STATUSES = frozenset({"running", "paused", "pending", "awaiting_approval"})


def job_status_utterance_facts(
    decision: WorkerRoute | Any,
    *,
    thread_id: str,
    briefing: dict[str, Any],
) -> dict[str, Any]:
    """Build utterance facts when routing targeted a specific job (or a single open job)."""
    jobs = job_runtime.list_jobs(thread_id)
    target_id = str(decision.target_id or "") if getattr(decision, "target_id", None) else ""
    job: dict[str, Any] | None = None
    if target_id:
        job = next((row for row in jobs if str(row.get("job_id")) == target_id), None)
    if not job:
        open_rows = [row for row in jobs if row.get("status") in _OPEN_JOB_STATUSES]
        if len(open_rows) == 1:
            job = open_rows[0]
    if not job:
        active = briefing.get("active_jobs") or []
        if len(active) == 1:
            aid = str(active[0].get("job_id") or "")
            job = next((row for row in jobs if str(row.get("job_id")) == aid), None) or dict(
                active[0]
            )
    if not job:
        return {"status_check_only": True}
    return {
        "job_id": job.get("job_id"),
        "worker": job.get("worker"),
        "job_status": job.get("status"),
        "label": job.get("label"),
        "status_check_only": True,
    }
