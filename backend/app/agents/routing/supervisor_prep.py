"""Supervisor prep: turn_context fields, human payload slice, token budget."""

from __future__ import annotations

from typing import Any

from app.agents.routing.dispatch_context import dispatch_root_id
from app.agents.routing.dispatch_materializer import ordered_field_references
from app.agents.turn.context import TurnContext
from app.config import settings
from app.db import Store
from app.llm.schemas import RouteTask, SupervisorPlan


def _url_count(context: dict[str, Any] | None) -> int:
    fields = (context or {}).get("custom_fields") or {}
    return len(ordered_field_references(fields))


def _active_job_count(context: dict[str, Any] | None) -> int:
    session = (context or {}).get("session_state") or {}
    return len(session.get("active_jobs") or [])


def plan_incomplete(plan: SupervisorPlan, context: dict[str, Any] | None) -> bool:
    """True when the Supervisor emitted no ``tasks`` and no conversation ``reply``."""
    _ = context
    if plan.tasks:
        return False
    if plan.source_error:
        return False
    return not bool((plan.reply or "").strip())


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
    resolved = (context or {}).get("resolved_refs") or {}
    referenced_count = len(resolved.get("node_ids") or [])
    scale = max(url_count, job_count, pending_count, referenced_count, 2)
    cap = supervisor_completion_cap()
    floor = max(supervisor_completion_floor(), 1024)
    if scale >= 3:
        floor = max(floor, 1536)
    scaled = min(cap, max(768, 256 * scale))
    return min(cap, max(scaled, floor))


def should_append_supervisor_reply(plan: SupervisorPlan, *, had_executable_tasks: bool) -> bool:
    if not had_executable_tasks or not plan.reply:
        return False
    return bool(plan.tasks)


def plan_needs_foreground_dispatch(plan: SupervisorPlan, *, scope_blocked: bool = False) -> bool:
    """True when any task requests a non-conversation foreground worker."""
    return any(
        not scope_blocked and task.dispatch and task.worker != "conversation" for task in plan.tasks
    )


def plan_status_intent(plan: SupervisorPlan) -> bool:
    return any(task.worker == "job_control" and task.intent == "job_status" for task in plan.tasks)


def supervisor_human_payload(text: str, turn: TurnContext) -> dict[str, Any]:
    """JSON for the Supervisor human message — slices ``turn``, no parallel re-packaging."""
    resolved = turn.get("resolved_refs") or {}
    hints = turn.get("routing_hints") or {}
    resolved_slice = {
        "node_ids": list(resolved.get("node_ids") or [])[:24],
        "by_name": resolved.get("by_name") or {},
        "unresolved_names": list(resolved.get("unresolved_names") or [])[:8],
        "symbols": resolved.get("symbols") or {},
        "ui_selected": list(resolved.get("ui_selected") or []),
    }
    routing_hints_slice = {
        "focus_root": hints.get("focus_root"),
        "current_source": hints.get("current_source"),
        "recent_turns": (hints.get("recent_turns") or [])[-4:],
    }
    return {
        "text": text,
        "project_scope_status": turn.get("project_scope_status"),
        "custom_fields": turn.get("custom_fields") or {},
        "resolved_refs": resolved_slice,
        "planning_contract": turn.get("planning_contract") or {},
        "session_state": turn.get("session_state") or {},
        "link_target_rows": turn.get("link_target_rows") or [],
        "reorg_hub_candidates": turn.get("reorg_hub_candidates") or [],
        "routing_hints": routing_hints_slice,
    }


def prepare_supervisor_fields(turn: TurnContext, project: Any) -> None:
    """Stamp Supervisor-only fields on ``turn`` (expects link targets after resolve)."""
    intro = (project.introduction or "").strip()
    turn["project_scope_status"] = "committed" if intro else "unset"
    fields = turn.get("custom_fields") or {}
    link_rows = turn.get("link_target_rows") or []
    session = turn.get("session_state") or {}
    active_jobs = list(session.get("active_jobs") or [])
    contract: dict[str, Any] = {
        "url_field_count": len(ordered_field_references(fields)),
        "link_target_ids": [str(row["id"]) for row in link_rows if row.get("id")],
    }
    if active_jobs:
        contract["active_job_ids"] = [
            str(job["job_id"]) for job in active_jobs if job.get("job_id")
        ][:12]
        contract["job_control_planning"] = (
            "One tasks row per distinct job action; use job_control *_job intents with "
            "target_id set to a job_id listed in session_state.active_jobs."
        )
    turn["planning_contract"] = contract


def _apply_intradoc_staging_to_task(
    task: RouteTask,
    routing_context: dict[str, Any],
    *,
    store: Store,
    project_id: str,
) -> RouteTask:
    fields = routing_context.get("custom_fields") or {}
    raw = str(fields.get("raw_text") or "").strip()
    root_id = dispatch_root_id(routing_context, store=store, project_id=project_id)
    if not raw or not root_id:
        return task
    if task.worker != "intradoc" or task.intent != "create_intradoc":
        return task
    return task.model_copy(
        update={
            "root_id": str(root_id),
            "source_field": None,
            "source_reference": None,
        }
    )


def apply_intradoc_staging_protocol(
    plan: SupervisorPlan,
    routing_context: dict[str, Any],
    *,
    store: Store,
    project_id: str,
) -> SupervisorPlan:
    """Post-LLM: intradoc on ``custom_fields.raw_text`` with a single selected paper ROOT."""
    if not plan.tasks:
        return plan
    tasks = [
        _apply_intradoc_staging_to_task(task, routing_context, store=store, project_id=project_id)
        for task in plan.tasks
    ]
    return plan.model_copy(update={"tasks": tasks})
