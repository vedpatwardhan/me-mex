"""Canonical LangGraph / dock-turn state shapes (04 dock refactor)."""

from __future__ import annotations

import operator
import os
from typing import Annotated, Any, TypedDict


def max_supervisor_passes() -> int:
    """Maximum Supervisor LLM calls allowed in one dock turn."""
    raw = os.getenv("MAX_SUPERVISOR_PASSES", "2").strip()
    try:
        return max(1, int(raw))
    except ValueError:
        return 2


class ResolvedRefs(TypedDict, total=False):
    """Node bindings for routing: this pass plus transcript-window ref_bindings."""

    node_ids: list[str]
    by_name: dict[str, str]
    ui_selected: list[str]
    routing_memory: dict[str, Any]
    unresolved_names: list[str]
    symbols: dict[str, str]


class SupervisorPassRecord(TypedDict, total=False):
    """One Supervisor routing invocation within a capped multi-pass loop."""

    pass_index: int
    worker: str
    intent: str
    needs_reference_resolution: bool
    unresolved_names: list[str]


class TurnState(TypedDict, total=False):
    """State for one dock turn on the LangGraph path."""

    text: str
    effective_text: str
    context_json: dict[str, Any]
    project_id: str
    thread_id: str
    turn_id: str
    scope_blocked: bool
    introduction_complete: bool
    routing_context: dict[str, Any]
    resolved_refs: ResolvedRefs
    supervisor_pass: int
    supervisor_history: list[SupervisorPassRecord]
    supervisor_decision: dict[str, Any]
    materialized_decisions: list[dict[str, Any]]
    work_queue: list[dict[str, Any]]
    job_control_results: list[dict[str, Any]]
    scratch_results: list[dict[str, Any]]
    sync_graph_write: bool
    last_job_control: dict[str, Any]
    dispatch_pending: bool
    already_running: bool
    conversation_only: bool
    speak_plan: dict[str, Any]
    clarify: dict[str, Any]
    dispatched_jobs: list[dict[str, Any]]
    job_ids: list[str]
    dispatched_worker: str | None
    jobs: Annotated[list[dict[str, Any]], operator.add]
    turn_outcome: str


def empty_resolved_refs() -> ResolvedRefs:
    """Return an empty ``ResolvedRefs`` mapping."""
    return {
        "node_ids": [],
        "by_name": {},
        "ui_selected": [],
        "routing_memory": {},
        "unresolved_names": [],
        "symbols": {},
    }
