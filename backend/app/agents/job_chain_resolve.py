"""Resolve chain blockers from supervisor routes and active jobs."""

from __future__ import annotations

from typing import Any

from app.llm.schemas import WorkerRoute

_CHAIN_PHRASES = (
    "when done",
    "once done",
    "when it finishes",
    "when that finishes",
    "after it completes",
    "after the gist",
    "after gist",
    "when the gist",
)


def _open_jobs(jobs: list[dict[str, Any]]) -> list[dict[str, Any]]:
    open_statuses = {"running", "paused", "pending", "awaiting_approval"}
    return [j for j in jobs if j.get("status") in open_statuses]


def infer_blockers_from_utterance(
    effective_text: str,
    jobs: list[dict[str, Any]],
) -> list[str]:
    lower = (effective_text or "").casefold()
    if not any(phrase in lower for phrase in _CHAIN_PHRASES):
        return []
    active = [j for j in _open_jobs(jobs) if j.get("status") in {"running", "paused"}]
    if len(active) == 1:
        return [str(active[0]["job_id"])]
    return []


def resolve_blocked_by_job_ids(
    route: WorkerRoute,
    jobs: list[dict[str, Any]],
    *,
    effective_text: str = "",
    fallback_job_id: str | None = None,
) -> list[str]:
    blockers: list[str] = []
    for jid in route.after_job_ids or []:
        if jid:
            blockers.append(str(jid))
    for key in route.after_affinity_keys or []:
        for job in reversed(jobs):
            if job.get("affinity_key") != key and str(job.get("worker") or "") != key:
                continue
            if job.get("status") in {"running", "paused", "pending", "awaiting_approval"}:
                blockers.append(str(job["job_id"]))
                break
    if fallback_job_id:
        blockers.append(str(fallback_job_id))
    inferred = infer_blockers_from_utterance(effective_text, jobs)
    blockers.extend(inferred)
    seen: set[str] = set()
    ordered: list[str] = []
    for jid in blockers:
        if jid in seen:
            continue
        seen.add(jid)
        ordered.append(jid)
    return ordered


def should_create_pending_job(route: WorkerRoute, blocked_by: list[str]) -> bool:
    return bool(route.defer or blocked_by)
