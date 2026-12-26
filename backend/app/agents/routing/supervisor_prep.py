"""Supervisor prep: turn_context fields, human payload slice, token budget."""

from __future__ import annotations

from typing import Any

from app.agents.routing.dispatch_context import dispatch_root_id
from app.agents.routing.dispatch_materializer import ordered_field_references
from app.agents.turn.context import TurnContext
from app.config import settings
from app.db import Store
from app.llm.schemas import WorkerRoute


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
    resolved = (context or {}).get("resolved_refs") or {}
    referenced_count = len(resolved.get("node_ids") or [])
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
    turn["planning_contract"] = {
        "url_field_count": len(ordered_field_references(fields)),
        "link_target_ids": [str(row["id"]) for row in link_rows if row.get("id")],
    }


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
