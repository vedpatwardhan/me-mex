"""LangGraph turn: project scope → context → resolve → supervisor → materialize → dispatch."""

from __future__ import annotations

import logging
from typing import Any, Literal

from langgraph.checkpoint.memory import MemorySaver
from langgraph.graph import END, StateGraph

from app.agents.routing.context_preprocessor import apply_custom_fields_to_text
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

_log = logging.getLogger("memex.v2.turn_graph")
_turn_checkpointer = MemorySaver()


def project_scope_gate_node(state: TurnState) -> dict[str, Any]:
    """Record project-scope readiness before routing (introduction text set)."""
    store = get_store()
    intro_ok = introduction_complete_for_project(store, state["project_id"])
    return {
        **state,
        "introduction_complete": intro_ok,
        "scope_blocked": False,
    }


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


def supervisor_route_node(state: TurnState) -> dict[str, Any]:
    """One Supervisor routing pass (sync LLM)."""
    store = get_store()
    turn_context = state["turn_context"]
    pass_index = int(state.get("supervisor_pass") or 0) + 1
    decision, effective, scope_blocked = resolve_turn_route(
        store=store,
        project_id=state["project_id"],
        thread_id=state["thread_id"],
        effective=state["text"],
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
        "effective_text": effective,
        "scope_blocked": scope_blocked,
        "turn_context": turn_context,
    }


def materialize_dispatches_node(state: TurnState) -> dict[str, Any]:
    """LangGraph node: Supervisor plan → work_queue, speak_plan, sync job_control/reorg."""
    return materialize_turn_dispatches(state)


def dispatch_jobs_node(state: TurnState) -> dict[str, Any]:
    """LangGraph node: enqueue jobs from ``work_queue``."""
    return dispatch_turn_jobs(state)


def _after_materialize(state: TurnState) -> Literal["dispatch_jobs", "finalize_turn"]:
    """Skip job enqueue when the graph already chose clarify."""
    if state.get("clarify"):
        return "finalize_turn"
    return "dispatch_jobs"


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
    """Wire and compile the turn LangGraph (planning through optional job enqueue)."""
    graph = StateGraph(TurnState)

    # Project scope: introduction text present? (no research writes until scope is saved.)
    graph.add_node("project_scope_gate", project_scope_gate_node)
    # ``turn_context`` is built in ``invoke_turn_graph`` only — not a graph node.
    # UI pins, ledger, utterance → resolved_refs before Supervisor plans workers.
    graph.add_node("resolve_references", resolve_references_node)
    # Single sync Supervisor call per visit; journals full ``tasks`` on the turn effect.
    graph.add_node("supervisor_route", supervisor_route_node)
    # Expand WorkerRoute into work_queue / speak_plan / clarify; may do sync scratch writes here.
    graph.add_node("materialize_dispatches", materialize_dispatches_node)
    # Enqueue foreground/background jobs from work_queue (no conversation LLM in this graph).
    graph.add_node("dispatch_jobs", dispatch_jobs_node)
    # Default turn_outcome, persist dock_turn_projection for checkpoint/debug, then END.
    graph.add_node("finalize_turn", finalize_turn_node)

    # Linear preamble: scope → resolve → supervisor → materialize (+ optional dispatch).
    graph.set_entry_point("project_scope_gate")
    graph.add_edge("project_scope_gate", "resolve_references")
    graph.add_edge("resolve_references", "supervisor_route")
    graph.add_edge("supervisor_route", "materialize_dispatches")
    # materialize may set clarify (no executable work); skip enqueue and go straight to finalize
    # so conversation_turn can speak the clarify payload without creating jobs.
    graph.add_conditional_edges(
        "materialize_dispatches",
        _after_materialize,
        {
            "dispatch_jobs": "dispatch_jobs",
            "finalize_turn": "finalize_turn",
        },
    )
    # Successful dispatch still ends at finalize so projection always reflects final job_ids/outcome.
    graph.add_edge("dispatch_jobs", "finalize_turn")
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


def invoke_turn_graph(
    *,
    text: str,
    context_json: dict[str, Any],
    project_id: str,
    thread_id: str,
    turn_id: str,
) -> TurnState:
    """Run the full turn graph synchronously (plan + dispatch; no conversation LLM).

    HTTP passes raw ``text`` + ``context_json`` here once. We never store ``context_json`` on
    ``TurnState`` — only the server-built ``turn_context`` packet that survives the graph:

    1. Merge authoritative ``custom_fields`` into the utterance (STT may be wrong on ids/URLs).
    2. ``build_turn_context`` assembles briefing-backed session snapshot, graph menu, hints.
    3. LangGraph nodes mutate that same ``turn_context`` (resolve refs, Supervisor prep fields).
    4. Workers/jobs receive ephemeral ``dispatch_snapshot`` copies, not a second state blob.
    """
    ctx = dict(context_json or {})
    utterance = apply_custom_fields_to_text(text, ctx)
    store = get_store()
    turn_context, _briefing = build_turn_context(
        store=store,
        project_id=project_id,
        thread_id=thread_id,
        ctx_json=ctx,
    )
    # Briefing is rebuilt later in conversation_turn for speak; not stored on TurnState.
    initial: TurnState = {
        "text": utterance,
        "effective_text": utterance,
        "turn_context": turn_context,
        "project_id": project_id,
        "thread_id": thread_id,
        "turn_id": turn_id,
        "supervisor_pass": 0,
    }
    config = {"configurable": {"thread_id": f"dock-turn:{thread_id}:{turn_id}"}}
    final = get_compiled_turn_graph().invoke(initial, config=config)
    _log.info(
        "turn_graph_complete thread_id=%s passes=%s outcome=%s jobs=%s",
        thread_id,
        final.get("supervisor_pass"),
        final.get("turn_outcome"),
        len(final.get("job_ids") or []),
    )
    return final
