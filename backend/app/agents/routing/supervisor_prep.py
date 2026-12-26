"""Supervisor prep: binding hints, human payload, slim planning_contract, token budget."""

from __future__ import annotations

from typing import Any

from app.agents.routing.dispatch_context import dispatch_root_id
from app.agents.routing.dispatch_materializer import ordered_field_references
from app.agents.routing.referenced_nodes import (
    link_target_rows_from_referenced,
    referenced_node_ids,
    referenced_node_row_map,
)
from app.agents.turn.context import TurnContext
from app.config import settings
from app.db import Store
from app.llm.schemas import WorkerRoute

RoutingBinding = dict[str, Any]


def routing_binding_hints(
    context: dict[str, Any] | None,
    *,
    store: Store,
    project_id: str,
) -> dict[str, Any]:
    """Structured facts for the Supervisor human JSON (URLs, jobs, link targets, reorg hubs)."""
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
    row_map = referenced_node_row_map(store, project_id, context or {})
    link_target_rows = link_target_rows_from_referenced(row_map, resolved_node_ids=resolved_ids)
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
    resolved_roots = [
        str(nid)
        for nid in (resolved.get("node_ids") or [])
        if str((row_map.get(str(nid)) or {}).get("node_kind") or "") == "ROOT"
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
    fields = (context or {}).get("custom_fields") or {}
    return len(ordered_field_references(fields))


def _active_job_count(context: dict[str, Any] | None) -> int:
    session = (context or {}).get("session_state") or {}
    return len(session.get("active_jobs") or [])


def plan_incomplete(decision: WorkerRoute, context: dict[str, Any] | None) -> bool:
    """True when Supervisor claimed multi-action but emitted no expandable plan.

    Multi-URL and multi-job validation lives in ``dispatch_materializer``; this only
    catches ``multi_action`` with empty ``dispatch_tasks`` and no ``fan_out_same_worker``.
    """
    tasks = decision.dispatch_tasks or []
    if tasks:
        return False
    if decision.fan_out_same_worker and decision.dispatch:
        return False
    return bool(decision.multi_action)


def supervisor_completion_floor() -> int:
    explicit = int(getattr(settings, "SUPERVISOR_COMPLETION_FLOOR", 0) or 0)
    if explicit > 0:
        return explicit
    name = (settings.LLM_MODEL_NAME or "").lower()
    if "3-3b" in name or "3b" in name:
        return 768
    return 1024


def supervisor_completion_cap() -> int:
    return int(getattr(settings, "SUPERVISOR_COMPLETION_MAX_TOKENS", 3072) or 3072)


def supervisor_max_tokens(context: dict[str, Any] | None) -> int:
    url_count = _url_count(context)
    job_count = _active_job_count(context)
    session = (context or {}).get("session_state") or {}
    pending_count = len(session.get("pending_jobs") or [])
    referenced_count = len(referenced_node_ids(context or {}))
    scale = max(url_count, job_count, pending_count, referenced_count, 2)
    cap = supervisor_completion_cap()
    floor = max(supervisor_completion_floor(), 1024)
    if scale >= 3:
        floor = max(floor, 1536)
    scaled = min(cap, max(768, 256 * scale))
    return min(cap, max(scaled, floor))


def should_append_supervisor_reply(decision: WorkerRoute, *, had_executable_tasks: bool) -> bool:
    if not had_executable_tasks or not decision.reply:
        return False
    return bool(decision.dispatch_tasks)


def supervisor_human_payload(
    text: str,
    routing_context: dict[str, Any],
    routing_binding: dict[str, Any],
) -> dict[str, Any]:
    """Trimmed JSON for the Supervisor human message (one call per dock turn)."""
    session = routing_context.get("session_state") or {}
    hints = routing_context.get("routing_hints") or {}

    def _jobs(bucket: str, limit: int = 10) -> list[dict[str, str]]:
        rows: list[dict[str, str]] = []
        for job in (session.get(bucket) or [])[:limit]:
            job_id = job.get("job_id")
            if not job_id:
                continue
            rows.append(
                {
                    "job_id": str(job_id),
                    "worker": str(job.get("worker") or ""),
                    "status": str(job.get("status") or ""),
                }
            )
        return rows

    resolved = routing_context.get("resolved_refs") or {}
    resolved_slice = {
        "node_ids": list(resolved.get("node_ids") or [])[:24],
        "by_name": resolved.get("by_name") or {},
        "unresolved_names": list(resolved.get("unresolved_names") or [])[:8],
        "symbols": resolved.get("symbols") or {},
        "ui_selected": list(resolved.get("ui_selected") or []),
    }
    return {
        "text": text,
        "project_scope_status": routing_context.get("project_scope_status"),
        "custom_fields": routing_context.get("custom_fields") or {},
        "pinned_root_id": routing_context.get("pinned_root_id"),
        "resolved_refs": resolved_slice,
        "routing_binding_hints": routing_binding,
        "planning_contract": routing_context.get("planning_contract") or {},
        "session_state": {
            "active_jobs": _jobs("active_jobs"),
            "pending_jobs": _jobs("pending_jobs"),
            "pending_approval_count": session.get("pending_approval_count") or 0,
        },
        "routing_hints": {
            "focus_root": hints.get("focus_root"),
            "current_source": hints.get("current_source"),
            "recent_turns": (hints.get("recent_turns") or [])[-4:],
        },
    }


def prepare_supervisor_fields(
    turn: TurnContext,
    project: Any,
    *,
    store: Store,
) -> RoutingBinding:
    """Mutate ``turn`` for Supervisor; return binding hints for the human payload."""
    intro = (project.introduction or "").strip()
    turn["project_scope_status"] = "committed" if intro else "unset"

    row_map = referenced_node_row_map(store, project.id, turn)
    resolved = turn.get("resolved_refs") or {}
    pin_ids = list(
        dict.fromkeys(
            [
                *(turn.get("selected_node_ids") or []),
                *(resolved.get("node_ids") or []),
            ]
        )
    )
    turn.pop("pinned_root_id", None)
    for node_id in pin_ids:
        if row_map.get(str(node_id), {}).get("node_kind") == "ROOT":
            turn["pinned_root_id"] = str(node_id)
            break

    hints = routing_binding_hints(turn, store=store, project_id=project.id)
    link_target_ids = [
        str(row["id"]) for row in (hints.get("link_target_rows") or []) if row.get("id")
    ]
    turn["planning_contract"] = {
        "url_field_count": len(hints.get("url_field_rows") or []),
        "link_target_ids": link_target_ids,
    }
    return hints


def apply_intradoc_staging_protocol(
    decision: Any,
    routing_context: dict[str, Any],
    *,
    store: Store,
    project_id: str,
) -> Any:
    """Post-LLM: intradoc on ``custom_fields.raw_text`` with a single selected paper ROOT."""
    if not isinstance(decision, WorkerRoute):
        return decision
    fields = routing_context.get("custom_fields") or {}
    raw = str(fields.get("raw_text") or "").strip()
    root_id = dispatch_root_id(routing_context, store=store, project_id=project_id)
    if not raw or not root_id:
        return decision
    if decision.worker != "intradoc" or decision.intent != "source_analysis":
        return decision
    return decision.model_copy(
        update={
            "root_id": str(root_id),
            "source_field": None,
            "source_reference": None,
        }
    )
