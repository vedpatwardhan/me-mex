"""LangGraph turn: scope → resolve → supervisor → materialize → finalize (plan only)."""

from __future__ import annotations

import json
import logging
import time
from collections.abc import Callable
from functools import wraps
from typing import Any, Literal

from langgraph.checkpoint.memory import MemorySaver
from langgraph.graph import END, StateGraph

from app.agents.routing.graph_reference_resolver import (
    introduction_complete_for_project,
    resolve_graph_references,
)
from app.agents.routing.turn_dispatch import resolve_turn_route
from app.agents.session.session_plane import flush_turn_ref_ledger, write_dock_turn_projection
from app.agents.turn.context import build_turn_context, merge_resolved_refs_in_place
from app.agents.turn.execute import dispatch_turn_jobs, materialize_turn_dispatches
from app.agents.turn.journal import append_turn_effect
from app.agents.turn.state import TurnState
from app.db import get_store
from app.services.phase_timing import log_phase

_log = logging.getLogger("memex.v2.turn_graph")
_turn_checkpointer = MemorySaver()


def _graph_metric_fields(state: TurnState) -> dict[str, Any]:
    text = state.get("text") or ""
    return {
        "turn_id": state.get("turn_id"),
        "thread_id": state.get("thread_id"),
        "project_id": state.get("project_id"),
        "user_text_len": len(text),
    }


def _timed_graph_node(
    phase: str,
) -> Callable[[Callable[..., dict[str, Any]]], Callable[..., dict[str, Any]]]:
    def decorator(fn: Callable[..., dict[str, Any]]) -> Callable[..., dict[str, Any]]:
        @wraps(fn)
        def wrapped(state: TurnState) -> dict[str, Any]:
            start = time.perf_counter()
            out = fn(state)
            ms = (time.perf_counter() - start) * 1000
            fields = _graph_metric_fields(state)
            merged = out if isinstance(out, dict) else {}
            if phase == "resolve_references":
                tc = merged.get("turn_context") or state.get("turn_context") or {}
                refs = (tc.get("resolved_refs") or {}).get("node_ids") or []
                fields["resolved_node_count"] = len(refs)
            elif phase == "supervisor_route":
                decision = (
                    merged.get("supervisor_decision") or state.get("supervisor_decision") or {}
                )
                fields["supervisor_task_count"] = len(decision.get("tasks") or [])
            elif phase == "materialize_dispatches":
                wq = merged.get("work_queue") or state.get("work_queue") or []
                fields["work_queue_len"] = len(wq)
            log_phase("turn_graph", phase, ms, **fields)
            return out

        return wrapped

    return decorator


@_timed_graph_node("project_scope_gate")
def project_scope_gate_node(state: TurnState) -> dict[str, Any]:
    """Record project-scope readiness before routing (introduction text set)."""
    store = get_store()
    intro_ok = introduction_complete_for_project(store, state["project_id"])
    return {
        **state,
        "introduction_complete": intro_ok,
        "scope_blocked": False,
    }


@_timed_graph_node("resolve_references")
def resolve_references_node(state: TurnState) -> dict[str, Any]:
    """LangGraph node: utterance + pins → ``resolved_refs``, then enrich ``turn_context``.

    Calls ``resolve_graph_references`` then ``merge_resolved_refs_in_place`` so the
    Supervisor sees ``resolved_refs`` and ``link_target_rows`` on the canonical ``turn_context``.
    """
    store = get_store()
    turn_context = state["turn_context"]
    resolved = resolve_graph_references(
        store=store,
        project_id=state["project_id"],
        routing_context=turn_context,
        utterance=state.get("text") or "",
        thread_id=state.get("thread_id") or "",
        turn_id=state.get("turn_id") or "",
    )
    merge_resolved_refs_in_place(
        turn_context,
        resolved,
        store=store,
        project_id=state["project_id"],
    )
    return {**state, "turn_context": turn_context}


@_timed_graph_node("supervisor_route")
def supervisor_route_node(state: TurnState) -> dict[str, Any]:
    """One Supervisor routing pass (sync LLM)."""
    store = get_store()
    turn_context = state["turn_context"]
    pass_index = int(state.get("supervisor_pass") or 0) + 1
    decision, scope_blocked = resolve_turn_route(
        store=store,
        project_id=state["project_id"],
        thread_id=state["thread_id"],
        utterance=state["text"],
        turn_context=turn_context,
    )
    turn_id = state.get("turn_id") or ""
    thread_id = state.get("thread_id") or ""
    if turn_id and thread_id:
        append_turn_effect(
            thread_id,
            turn_id=turn_id,
            kind="supervisor_plan",
            forward={
                "pass": pass_index,
                "tasks": [
                    {
                        "worker": task.worker,
                        "intent": task.intent,
                        "dispatch": task.dispatch,
                    }
                    for task in decision.tasks
                ],
            },
            inverse={},
        )
    return {
        **state,
        "supervisor_pass": pass_index,
        "supervisor_decision": decision.model_dump(),
        "scope_blocked": scope_blocked,
        "turn_context": turn_context,
    }


@_timed_graph_node("materialize_dispatches")
def materialize_dispatches_node(state: TurnState) -> dict[str, Any]:
    """LangGraph node: Supervisor plan → work_queue, conversation brief, sync job_control/reorg."""
    return materialize_turn_dispatches(state)


def _after_materialize(state: TurnState) -> Literal["finalize_turn"]:
    """Materialize always ends at finalize; enqueue is outside this compiled graph."""
    return "finalize_turn"


@_timed_graph_node("finalize_turn")
def finalize_turn_node(state: TurnState) -> dict[str, Any]:
    """Persist turn projection for session checkpoint / debug."""
    updated = dict(state)
    if not updated.get("turn_outcome"):
        updated["turn_outcome"] = "routed"
    thread_id = state.get("thread_id") or ""
    turn_id = state.get("turn_id") or ""
    turn_context = state.get("turn_context") or {}
    resolved = turn_context.get("resolved_refs") or {}
    if thread_id and turn_id and resolved:
        flush_turn_ref_ledger(
            thread_id,
            turn_id,
            resolved,
            store=get_store(),
            project_id=state.get("project_id"),
        )
    write_dock_turn_projection(state["thread_id"], state=updated)
    return updated


def build_turn_graph():
    """Compile the planning subgraph (through materialize + checkpoint projection).

    Populates ``work_queue`` on state; see ``dispatch_tasks`` in ``conversation_turn.py``.
    """
    graph = StateGraph(TurnState)

    # Project scope: introduction text present? (no research writes until scope is saved.)
    graph.add_node("project_scope_gate", project_scope_gate_node)
    # ``turn_context`` is built in ``invoke_turn_graph`` only — not a graph node.
    # UI pins, ledger, utterance → resolved_refs before Supervisor plans workers.
    graph.add_node("resolve_references", resolve_references_node)
    # Single sync Supervisor call per visit; journals full ``tasks`` on the turn effect.
    graph.add_node("supervisor_route", supervisor_route_node)
    # Expand WorkerRoute into work_queue / conversation brief / clarify (no worker execution).
    graph.add_node("materialize_dispatches", materialize_dispatches_node)
    # Default turn_outcome, persist dock_turn_projection for checkpoint/debug, then END.
    graph.add_node("finalize_turn", finalize_turn_node)

    graph.set_entry_point("project_scope_gate")
    graph.add_edge("project_scope_gate", "resolve_references")
    graph.add_edge("resolve_references", "supervisor_route")
    graph.add_edge("supervisor_route", "materialize_dispatches")
    graph.add_conditional_edges(
        "materialize_dispatches",
        _after_materialize,
        {"finalize_turn": "finalize_turn"},
    )
    graph.add_edge("finalize_turn", END)
    # Checkpointer: per-invoke thread_id in invoke_turn_graph config, not this compile-time singleton.
    return graph.compile(checkpointer=_turn_checkpointer)


_compiled_turn_graph = None


def get_compiled_turn_graph():
    """Lazy singleton for the turn LangGraph."""
    global _compiled_turn_graph
    if _compiled_turn_graph is None:
        _compiled_turn_graph = build_turn_graph()
    return _compiled_turn_graph


def dispatch_tasks(state: TurnState) -> TurnState:
    """Run ``work_queue`` via ``dispatch_turn_jobs``; refresh checkpoint projection.

    Called from ``astream_conversation_turn`` (overlapped with conversation worker stream), not from
    ``invoke_turn_graph``. Clarify turns skip this entirely in ``conversation_turn``; materialize
    leaves ``dispatch_pending`` false and no ``work_queue``.
    """
    start = time.perf_counter()
    updated = dispatch_turn_jobs(state)
    log_phase(
        "dock",
        "dispatch_enqueue",
        (time.perf_counter() - start) * 1000,
        work_queue_len=len(state.get("work_queue") or []),
        dispatched_jobs_len=len(updated.get("dispatched_jobs") or []),
        **_graph_metric_fields(state),
    )
    return finalize_turn_node(updated)


def invoke_turn_graph(
    *,
    text: str,
    context_json: dict[str, Any],
    project_id: str,
    thread_id: str,
    turn_id: str,
) -> TurnState:
    """Run the planning graph synchronously (Supervisor + materialize only).

    Returns ``turn_state`` with ``supervisor_decision``, ``work_queue``, and ``session_briefing``.
    ``astream_conversation_worker`` and ``dispatch_tasks`` run in ``astream_conversation_turn`` afterward.

    HTTP passes raw ``text`` + ``context_json`` once; only ``turn_context`` is kept on ``TurnState``.
    """
    ctx = dict(context_json or {})
    store = get_store()
    base_fields = {
        "turn_id": turn_id,
        "thread_id": thread_id,
        "project_id": project_id,
        "user_text_len": len(text or ""),
    }
    ctx_start = time.perf_counter()
    # One session briefing per turn; Supervisor sees ``session_state`` slice only.
    turn_context, _briefing = build_turn_context(
        store=store,
        project_id=project_id,
        thread_id=thread_id,
        ctx_json=ctx,
    )
    log_phase(
        "turn_graph",
        "build_turn_context",
        (time.perf_counter() - ctx_start) * 1000,
        session_briefing_chars=len(
            json.dumps(turn_context.get("session_briefing") or {}, ensure_ascii=False)
        ),
        **base_fields,
    )
    wc = ctx.get("worker_completion")
    if isinstance(wc, dict) and wc:
        turn_context.setdefault("planning_contract", {})
        turn_context["planning_contract"]["worker_completion"] = dict(wc)
    initial: TurnState = {
        "text": text,
        "turn_context": turn_context,
        "project_id": project_id,
        "thread_id": thread_id,
        "turn_id": turn_id,
        "supervisor_pass": 0,
    }
    config = {"configurable": {"thread_id": f"conversation-turn:{thread_id}:{turn_id}"}}
    invoke_start = time.perf_counter()
    final = get_compiled_turn_graph().invoke(initial, config=config)
    log_phase(
        "turn_graph",
        "invoke_total",
        (time.perf_counter() - invoke_start) * 1000,
        turn_outcome=final.get("turn_outcome"),
        supervisor_pass=final.get("supervisor_pass"),
        job_ids_len=len(final.get("job_ids") or []),
        **base_fields,
    )
    # Hoist briefing for Conversation stream (lives on ``turn_context`` through the graph).
    tc = final.get("turn_context") or {}
    if tc.get("session_briefing") is not None:
        final["session_briefing"] = tc["session_briefing"]
    _log.info(
        "turn_graph_complete thread_id=%s passes=%s outcome=%s jobs=%s",
        thread_id,
        final.get("supervisor_pass"),
        final.get("turn_outcome"),
        len(final.get("job_ids") or []),
    )
    return final
