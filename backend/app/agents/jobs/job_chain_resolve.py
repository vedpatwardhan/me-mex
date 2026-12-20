"""Resolve chain blockers from supervisor routes and active jobs."""

from __future__ import annotations

from typing import Any

from app.llm.schemas import WorkerRoute

_OPEN_STATUSES = frozenset({"running", "paused", "pending", "awaiting_approval"})


def _open_jobs(jobs: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Filter job rows to statuses that can still block chained successors."""
    return [j for j in jobs if j.get("status") in _OPEN_STATUSES]


def route_declares_chain(route: WorkerRoute) -> bool:
    """Return True when the Supervisor route requests deferral or explicit predecessors."""
    return bool(route.defer or route.after_job_ids or route.after_affinity_keys)


def link_route_awaits_predecessor_root(route: WorkerRoute) -> bool:
    """True when ROOT may be filled from a chained / blocked predecessor (e.g. gist commit)."""
    return bool(route.defer or route.after_job_ids or route.after_affinity_keys)


def _dedupe_job_ids(blockers: list[str]) -> list[str]:
    """Preserve order while removing empty or duplicate blocker job ids."""
    seen: set[str] = set()
    ordered: list[str] = []
    for jid in blockers:
        if not jid or jid in seen:
            continue
        seen.add(jid)
        ordered.append(jid)
    return ordered


def _is_bare_worker_token(key: str) -> bool:
    """Return True for affinity keys that name a worker kind without ``worker:project`` form."""
    return bool(key) and ":" not in key


def _match_key_in_job_list(key: str, jobs: list[dict[str, Any]]) -> str | None:
    """Resolve one after_affinity key against a bounded job list (registry or scoped thread)."""
    for job in jobs:
        if job.get("affinity_key") == key and job.get("job_id"):
            return str(job["job_id"])
    if not _is_bare_worker_token(key):
        return None
    matches = [
        j for j in jobs if str(j.get("worker") or j.get("kind") or "") == key and j.get("job_id")
    ]
    if len(matches) == 1:
        return str(matches[0]["job_id"])
    return None


def _resolve_after_affinity_keys(
    keys: list[str],
    jobs: list[dict[str, Any]],
    *,
    parent_turn_id: str | None = None,
    open_only: bool = True,
) -> list[str]:
    """Resolve each affinity key to a job id from ``jobs``, optionally same-turn and open-only."""
    blockers: list[str] = []
    pool = _open_jobs(jobs) if open_only else jobs
    if parent_turn_id:
        pool = [j for j in pool if str(j.get("parent_turn_id") or "") == parent_turn_id]
    for key in keys:
        jid = _match_key_in_job_list(key, pool)
        if jid:
            blockers.append(jid)
    return blockers


def resolve_blocked_by_job_ids(
    route: WorkerRoute,
    jobs: list[dict[str, Any]],
    *,
    effective_text: str = "",
    fallback_job_id: str | None = None,
    parent_turn_id: str | None = None,
) -> list[str]:
    """Map ``after_job_ids`` / ``after_affinity_keys`` on a route to concrete blocker ids.

    Args:
        route: Supervisor worker route possibly declaring chain metadata.
        jobs: Thread job snapshots visible to dispatch.
        effective_text: Unused; reserved for future affinity matching on utterances.
        fallback_job_id: Job id appended when same-turn dispatch needs an implicit blocker.
        parent_turn_id: When set, affinity resolution is scoped to jobs from that turn.

    Returns:
        Deduplicated list of predecessor job ids.
    """
    known_job_ids = {str(j.get("job_id")) for j in jobs if j.get("job_id")}
    blockers: list[str] = []
    for jid in route.after_job_ids or []:
        if jid and str(jid) in known_job_ids:
            blockers.append(str(jid))
    pool = _open_jobs(jobs)
    if parent_turn_id:
        pool = [j for j in pool if str(j.get("parent_turn_id") or "") == parent_turn_id]
    for key in route.after_affinity_keys or []:
        jid = _match_key_in_job_list(key, pool)
        if jid:
            blockers.append(jid)
    if fallback_job_id:
        blockers.append(str(fallback_job_id))
    return _dedupe_job_ids(blockers)


def resolve_chain_blockers(
    route: WorkerRoute,
    jobs: list[dict[str, Any]],
    *,
    same_turn_jobs: list[dict[str, Any]] | None = None,
    parent_turn_id: str | None = None,
    fallback_job_id: str | None = None,
    effective_text: str = "",
) -> list[str]:
    """
    Worker-agnostic chain blocker resolution.
    Same-turn registry is consulted first when the route declares a chain.
    """
    if not route_declares_chain(route) and not fallback_job_id:
        return []

    known_job_ids = {str(j.get("job_id")) for j in jobs if j.get("job_id")}
    for j in same_turn_jobs or []:
        if j.get("job_id"):
            known_job_ids.add(str(j["job_id"]))

    blockers: list[str] = []
    for jid in route.after_job_ids or []:
        if jid and str(jid) in known_job_ids:
            blockers.append(str(jid))

    registry = list(same_turn_jobs or [])
    keys = list(route.after_affinity_keys or [])
    if registry and keys and route_declares_chain(route):
        for key in keys:
            jid = _match_key_in_job_list(key, registry)
            if jid and jid not in blockers:
                blockers.append(jid)
        if blockers:
            if fallback_job_id:
                blockers.append(str(fallback_job_id))
            return _dedupe_job_ids(blockers)

    if keys and not blockers:
        blockers.extend(
            _resolve_after_affinity_keys(
                keys,
                jobs,
                parent_turn_id=parent_turn_id,
                open_only=True,
            )
        )

    if fallback_job_id:
        blockers.append(str(fallback_job_id))
    return _dedupe_job_ids(blockers)


def should_create_pending_job(route: WorkerRoute, blocked_by: list[str]) -> bool:
    """Return True when dispatch should enqueue a pending job instead of running inline."""
    return bool(route.defer or blocked_by)
