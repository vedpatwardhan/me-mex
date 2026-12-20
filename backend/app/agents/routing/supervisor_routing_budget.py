"""Supervisor completion budget and binding hints (no post-LLM plan synthesis)."""

from __future__ import annotations

from typing import Any

from app.agents.routing.dispatch_materializer import ordered_field_references
from app.config import settings
from app.llm.schemas import WorkerRoute

_SOURCE_WORKERS = frozenset({"gist", "intradoc", "link", "reorg", "retrieval"})


def routing_binding_hints(context: dict[str, Any] | None) -> dict[str, Any]:
    """Derive structured hints that bind Supervisor JSON to session and graph facts.

    Args:
        context: Full routing context with fields, session, memory, and graph.

    Returns:
        Dict of URL fields, jobs, pending chains, link targets, and preferred ROOT.
    """
    fields = (context or {}).get("custom_fields") or {}
    session = (context or {}).get("session_state") or {}
    url_field_rows = [
        {"field": name, "reference": ref} for name, ref in ordered_field_references(fields)
    ]
    job_rows: list[dict[str, str]] = []
    for bucket in ("active_jobs", "recent_jobs"):
        for job in session.get(bucket) or []:
            job_id = job.get("job_id")
            if not job_id:
                continue
            job_rows.append(
                {
                    "job_id": str(job_id),
                    "worker": str(job.get("worker") or ""),
                    "status": str(job.get("status") or ""),
                    "label": str(job.get("label") or "")[:120],
                }
            )
    crowded = (context or {}).get("reorg_hub_candidates") or []
    resolved = (context or {}).get("resolved_refs") or {}
    resolved_ids = {str(nid) for nid in (resolved.get("node_ids") or [])}
    link_target_rows: list[dict[str, str]] = []
    _link_kinds = frozenset({"CONCEPT_M", "INSIGHT", "HUB", "ROOT"})
    for node in (context or {}).get("graph_candidates") or []:
        if not node.get("id"):
            continue
        kind = str(node.get("node_kind") or "")
        nid = str(node["id"])
        if kind not in _link_kinds and nid not in resolved_ids:
            continue
        if kind in {"CONCEPT_M", "INSIGHT", "HUB"} or nid in resolved_ids:
            link_target_rows.append(
                {
                    "id": nid,
                    "title": str(node.get("title") or "")[:180],
                    "node_kind": kind,
                }
            )
    pending_rows: list[dict[str, Any]] = []
    for job in session.get("pending_jobs") or []:
        job_id = job.get("job_id")
        if job_id:
            pending_rows.append(
                {
                    "job_id": str(job_id),
                    "worker": str(job.get("worker") or ""),
                    "status": str(job.get("status") or ""),
                    "blocked_by_job_ids": list(job.get("blocked_by_job_ids") or []),
                }
            )
    singular_active_jobs: list[dict[str, str]] = []
    by_worker: dict[str, list[str]] = {}
    for job in session.get("active_jobs") or []:
        worker = str(job.get("worker") or "")
        job_id = job.get("job_id")
        if worker and job_id:
            by_worker.setdefault(worker, []).append(str(job_id))
    for worker, job_ids in by_worker.items():
        if len(job_ids) == 1:
            singular_active_jobs.append({"worker": worker, "job_id": job_ids[0]})
    preferred_link_root_id: str | None = None
    graph_by_id = {
        str(n.get("id")): n for n in (context or {}).get("graph_candidates") or [] if n.get("id")
    }
    resolved_roots = [
        str(nid)
        for nid in (resolved.get("node_ids") or [])
        if str((graph_by_id.get(str(nid)) or {}).get("node_kind") or "") == "ROOT"
    ]
    if len(resolved_roots) == 1:
        preferred_link_root_id = resolved_roots[0]
    return {
        "url_field_rows": url_field_rows,
        "job_rows": job_rows,
        "pending_job_rows": pending_rows,
        "crowded_hub_rows": crowded,
        "link_target_rows": link_target_rows,
        "singular_active_jobs": singular_active_jobs,
        "preferred_link_root_id": preferred_link_root_id,
    }


def _url_count(context: dict[str, Any] | None) -> int:
    """Count custom fields that contain at least one source reference.

    Args:
        context: Routing context with ``custom_fields``.

    Returns:
        Number of fields with URLs or arXiv ids.
    """
    fields = (context or {}).get("custom_fields") or {}
    return len(ordered_field_references(fields))


def _active_job_count(context: dict[str, Any] | None) -> int:
    """Return the number of jobs in ``session_state.active_jobs``.

    Args:
        context: Routing context with optional session_state.

    Returns:
        Length of the active jobs list.
    """
    session = (context or {}).get("session_state") or {}
    return len(session.get("active_jobs") or [])


def plan_incomplete(decision: WorkerRoute, context: dict[str, Any] | None) -> bool:
    """Return whether Supervisor output likely failed multi-action planning.

    Used for tests and logging; steers conversation fallback away from naively
    streaming ``decision.reply`` when ``dispatch_tasks`` was expected.

    Args:
        decision: Supervisor ``WorkerRoute`` for the turn.
        context: Routing context for URL and job counts.

    Returns:
        True when planning looks underspecified for the session shape.
    """
    tasks = decision.dispatch_tasks or []
    if tasks:
        return False

    if decision.fan_out_same_worker and decision.dispatch and decision.worker in _SOURCE_WORKERS:
        return False

    if decision.multi_action and not tasks and not decision.fan_out_same_worker:
        return True

    url_count = _url_count(context)
    if url_count >= 2:
        if decision.worker == "conversation" and not decision.dispatch and decision.reply:
            return True
        if (
            decision.dispatch
            and decision.worker in _SOURCE_WORKERS
            and (decision.source_field or decision.source_reference)
        ):
            return True

    return bool(
        _active_job_count(context) >= 2
        and decision.worker == "job_control"
        and decision.intent == "job_control"
        and not tasks
    )


def supervisor_completion_floor() -> int:
    """Minimum completion token budget for Supervisor ``WorkerRoute`` JSON.

    Returns:
        Floor from settings or a default based on ``LLM_MODEL_NAME``.
    """
    explicit = int(getattr(settings, "SUPERVISOR_COMPLETION_FLOOR", 0) or 0)
    if explicit > 0:
        return explicit
    name = (settings.LLM_MODEL_NAME or "").lower()
    if "3-3b" in name or "3b" in name:
        return 768
    return 1024


def supervisor_completion_cap() -> int:
    """Upper bound on Supervisor completion tokens from settings.

    Returns:
        Value of ``SUPERVISOR_COMPLETION_MAX_TOKENS`` (default 3072).
    """
    return int(getattr(settings, "SUPERVISOR_COMPLETION_MAX_TOKENS", 3072) or 3072)


def supervisor_max_tokens(context: dict[str, Any] | None) -> int:
    """Scale Supervisor max completion tokens from session and routing complexity.

    Args:
        context: Routing context (URLs, jobs, graph size, custom fields).

    Returns:
        Token limit between floor and cap for the Supervisor routing call.
    """
    url_count = _url_count(context)
    job_count = _active_job_count(context)
    session = (context or {}).get("session_state") or {}
    pending_count = len(session.get("pending_jobs") or [])
    graph_targets = len((context or {}).get("graph_candidates") or [])
    scale = max(
        url_count,
        job_count,
        pending_count,
        len((context or {}).get("custom_fields") or {}),
        graph_targets,
        2,
    )
    cap = supervisor_completion_cap()
    floor = max(supervisor_completion_floor(), 1408)
    contract = (context or {}).get("planning_contract") or {}
    if contract.get("prefer_dispatch_tasks_for_source_and_link"):
        floor = max(floor, 1920)
    if contract.get("example_dispatch_tasks") or contract.get("example_three_paper_dispatch_tasks"):
        floor = max(floor, 2048)
    if scale >= 2:
        floor = max(floor, 1280)
    if scale >= 3:
        floor = max(floor, 1760)
    if job_count + pending_count >= 1 and url_count >= 1:
        floor = max(floor, 1408)
    scaled = min(cap, max(768, 256 * scale))
    return min(cap, max(scaled, floor))


def should_append_supervisor_reply(decision: WorkerRoute, *, had_executable_tasks: bool) -> bool:
    """Whether to stream ``decision.reply`` after dispatch interim utterances.

    Args:
        decision: Supervisor route; reply is only considered when set.
        had_executable_tasks: True when jobs or controls ran this turn.

    Returns:
        True only when executable work ran and ``dispatch_tasks`` included a reply.
    """
    if not had_executable_tasks or not decision.reply:
        return False
    return bool(decision.dispatch_tasks)
