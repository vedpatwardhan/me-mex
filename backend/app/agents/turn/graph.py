"""LangGraph turn: project scope → context → resolve → supervisor → materialize → dispatch."""

from __future__ import annotations

import logging
from typing import Any, Literal

from langgraph.checkpoint.memory import MemorySaver
from langgraph.graph import END, StateGraph

from app.agents.routing.graph_reference_resolver import (
    introduction_complete_for_project,
    resolve_graph_references,
)
from app.agents.routing.turn_dispatch import resolve_turn_route
from app.agents.session.session_plane import write_dock_turn_projection
from app.agents.turn.context import apply_resolved_refs_to_context, build_turn_context
from app.agents.turn.execute import dispatch_jobs_node, materialize_dispatches_node
from app.agents.turn.journal import append_turn_effect
from app.agents.turn.state import (
    SupervisorPassRecord,
    TurnState,
    max_supervisor_passes,
)
from app.db import get_store
from app.llm.schemas import WorkerRoute

_log = logging.getLogger("memex.v2.turn_graph")
_turn_checkpointer = MemorySaver()


def project_scope_gate_node(state: TurnState) -> dict[str, Any]:
    """Record project-scope readiness before routing (introduction text set)."""
    store = get_store()
    intro_ok = introduction_complete_for_project(store, state["project_id"])
    return {
        **state,
        "introduction_complete": intro_ok,
        "scope_blocked": not intro_ok,
    }


def build_turn_context_node(state: TurnState) -> dict[str, Any]:
    """Load briefing-backed routing context once per turn."""
    store = get_store()
    routing_context, _briefing = build_turn_context(
        store=store,
        project_id=state["project_id"],
        thread_id=state["thread_id"],
        ctx_json=dict(state.get("context_json") or {}),
    )
    return {**state, "routing_context": routing_context}


def resolve_references_node(state: TurnState) -> dict[str, Any]:
    """Deterministic reference resolution (UI, memory, names)."""
    store = get_store()
    routing_context = dict(state.get("routing_context") or {})
    pending_names: list[str] = []
    if state.get("supervisor_decision"):
        dec = WorkerRoute.model_validate(state["supervisor_decision"])
        pending_names = list(dec.unresolved_names or [])
    resolved = resolve_graph_references(
        store=store,
        project_id=state["project_id"],
        routing_context=routing_context,
        extra_names=pending_names,
        thread_id=state.get("thread_id") or "",
        turn_id=state.get("turn_id") or "",
    )
    merged_context = apply_resolved_refs_to_context(
        routing_context,
        resolved,
        store=store,
        project_id=state["project_id"],
    )
    return {
        **state,
        "resolved_refs": resolved,
        "routing_context": merged_context,
    }


def supervisor_route_node(state: TurnState) -> dict[str, Any]:
    """One Supervisor routing pass (sync LLM)."""
    store = get_store()
    routing_context = dict(state.get("routing_context") or {})
    pass_index = int(state.get("supervisor_pass") or 0) + 1
    decision, effective, scope_blocked = resolve_turn_route(
        store=store,
        project_id=state["project_id"],
        thread_id=state["thread_id"],
        text=state["text"],
        context_json=routing_context,
    )
    record: SupervisorPassRecord = {
        "pass_index": pass_index,
        "worker": decision.worker,
        "intent": decision.intent,
        "needs_reference_resolution": bool(decision.needs_reference_resolution),
        "unresolved_names": list(decision.unresolved_names or []),
    }
    history = list(state.get("supervisor_history") or [])
    history.append(record)
    turn_id = state.get("turn_id") or ""
    thread_id = state.get("thread_id") or ""
    if turn_id and thread_id:
        append_turn_effect(
            thread_id,
            turn_id=turn_id,
            kind="supervisor_pass",
            forward={"pass": pass_index, "worker": decision.worker},
            inverse={},
        )
    return {
        **state,
        "supervisor_pass": pass_index,
        "supervisor_history": history,
        "supervisor_decision": decision.model_dump(),
        "effective_text": effective,
        "scope_blocked": scope_blocked,
    }


def _after_supervisor(
    state: TurnState,
) -> Literal["resolve_references", "materialize_dispatches"]:
    """Conditional edge: second pass only for structured missing refs."""
    decision = WorkerRoute.model_validate(state.get("supervisor_decision") or {})
    pass_index = int(state.get("supervisor_pass") or 0)
    cap = max_supervisor_passes()
    if (
        decision.needs_reference_resolution
        and (decision.unresolved_names or [])
        and pass_index < cap
    ):
        return "resolve_references"
    return "materialize_dispatches"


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
    write_dock_turn_projection(state["thread_id"], state=updated)
    return updated


def build_turn_graph():
    """Wire and compile the turn LangGraph (planning through optional job enqueue)."""
    graph = StateGraph(TurnState)

    # Project scope: introduction text present? (no research writes until scope is saved.)
    graph.add_node("project_scope_gate", project_scope_gate_node)
    # One session briefing + routing_context blob per turn; kept separate from Supervisor so
    # resolve/supervisor nodes can re-run without re-fetching briefing on multi-pass.
    graph.add_node("build_turn_context", build_turn_context_node)
    # UI pins, memory, and named nodes → concrete graph ids; runs before pass 1 and again when
    # Supervisor returns unresolved structured names (loop below).
    graph.add_node("resolve_references", resolve_references_node)
    # Single sync Supervisor call per visit; increments supervisor_pass and journals the pass.
    graph.add_node("supervisor_route", supervisor_route_node)
    # Expand WorkerRoute into work_queue / speak_plan / clarify; may do sync scratch writes here.
    graph.add_node("materialize_dispatches", materialize_dispatches_node)
    # Enqueue foreground/background jobs from work_queue (no conversation LLM in this graph).
    graph.add_node("dispatch_jobs", dispatch_jobs_node)
    # Default turn_outcome, persist dock_turn_projection for checkpoint/debug, then END.
    graph.add_node("finalize_turn", finalize_turn_node)

    # Linear preamble: scope → context → first resolution → first supervisor pass.
    graph.set_entry_point("project_scope_gate")
    graph.add_edge("project_scope_gate", "build_turn_context")
    graph.add_edge("build_turn_context", "resolve_references")
    graph.add_edge("resolve_references", "supervisor_route")
    # Multi-pass cap (MAX_SUPERVISOR_PASSES, default 2): only loop resolve→supervisor when
    # Supervisor asked for structured names we can fix deterministically—not for open-ended chat.
    graph.add_conditional_edges(
        "supervisor_route",
        _after_supervisor,
        {
            "resolve_references": "resolve_references",
            "materialize_dispatches": "materialize_dispatches",
        },
    )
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
    """Run the full turn graph synchronously (plan + dispatch; no conversation LLM)."""
    initial: TurnState = {
        "text": text,
        "context_json": dict(context_json or {}),
        "project_id": project_id,
        "thread_id": thread_id,
        "turn_id": turn_id,
        "supervisor_pass": 0,
        "supervisor_history": [],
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
