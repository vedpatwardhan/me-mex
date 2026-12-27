"""Canonical LangGraph / dock-turn state shapes (04 dock refactor)."""

from __future__ import annotations

import operator
from typing import Annotated, Any, Literal, TypedDict

# ``work_queue`` row ``kind``: inline handler, deferred pending job, or background worker.
WorkQueueKind = Literal["inline", "pending", "background"]


class ResolvedRefs(TypedDict, total=False):
    """Node bindings for routing: this pass plus transcript-window ref_bindings."""

    node_ids: list[str]
    by_name: dict[str, str]
    bindings_this_turn: dict[str, str]
    ui_selected: list[str]
    routing_hints: dict[str, Any]
    unresolved_names: list[str]
    symbols: dict[str, str]


class TurnState(TypedDict, total=False):
    """State for one dock turn on the LangGraph path."""

    text: str
    effective_text: str
    turn_context: dict[str, Any]
    project_id: str
    thread_id: str
    turn_id: str
    scope_blocked: bool
    introduction_complete: bool
    supervisor_pass: int
    supervisor_decision: dict[str, Any]
    materialized_decisions: list[dict[str, Any]]
    work_queue: list[dict[str, Any]]
    job_control_results: list[dict[str, Any]]
    reorg_sync_results: list[dict[str, Any]]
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
    session_briefing: dict[str, Any]


def empty_resolved_refs() -> ResolvedRefs:
    """Return an empty ``ResolvedRefs`` mapping."""
    return {
        "node_ids": [],
        "by_name": {},
        "bindings_this_turn": {},
        "ui_selected": [],
        "routing_hints": {},
        "unresolved_names": [],
        "symbols": {},
    }
