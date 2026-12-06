"""Resolve chain blockers from supervisor routes and active jobs."""

from __future__ import annotations

from typing import Any

from app.llm.schemas import WorkerRoute


def _open_jobs(jobs: list[dict[str, Any]]) -> list[dict[str, Any]]:
    open_statuses = {"running", "paused", "pending", "awaiting_approval"}
    return [j for j in jobs if j.get("status") in open_statuses]


def link_route_awaits_predecessor_root(route: WorkerRoute) -> bool:
    """True when ROOT may be filled from a chained / blocked predecessor (e.g. gist commit)."""
    return bool(route.defer or route.after_job_ids or route.after_affinity_keys)


def resolve_blocked_by_job_ids(
    route: WorkerRoute,
    jobs: list[dict[str, Any]],
    *,
    effective_text: str = "",
    fallback_job_id: str | None = None,
) -> list[str]:
    known_job_ids = {str(j.get("job_id")) for j in jobs if j.get("job_id")}
    blockers: list[str] = []
    for jid in route.after_job_ids or []:
        if jid and str(jid) in known_job_ids:
            blockers.append(str(jid))
    if (route.after_job_ids or route.defer) and not blockers:
        for job in reversed(_open_jobs(jobs)):
            if str(job.get("worker")) == "gist" and str(job.get("status")) in {
                "running",
                "paused",
            }:
                blockers.append(str(job["job_id"]))
                break
    for key in route.after_affinity_keys or []:
        for job in reversed(jobs):
            if job.get("affinity_key") != key and str(job.get("worker") or "") != key:
                continue
            if job.get("status") in {"running", "paused", "pending", "awaiting_approval"}:
                blockers.append(str(job["job_id"]))
                break
    if fallback_job_id:
        blockers.append(str(fallback_job_id))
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


def augment_link_chain_route(
    route: WorkerRoute,
    jobs: list[dict[str, Any]],
    *,
    effective_text: str = "",
) -> WorkerRoute:
    """If link placement needs a gist ROOT that is not committed yet, queue behind the open gist."""
    if route.worker != "link" or not route.dispatch:
        return route
    if route.defer or route.after_job_ids or route.after_affinity_keys:
        return route
    if route.root_id:
        return route

    inflight = [
        j
        for j in jobs
        if str(j.get("worker")) == "gist" and str(j.get("status")) in {"running", "paused"}
    ]
    if not inflight:
        return route

    gist_job_id = str(inflight[-1]["job_id"])
    return route.model_copy(update={"defer": True, "after_job_ids": [gist_job_id]})
