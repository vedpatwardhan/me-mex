"""LangGraph dock turn: scope → context → resolve → supervisor → materialize → dispatch."""

from __future__ import annotations

import logging
from typing import Any, Literal

from langgraph.checkpoint.memory import MemorySaver
from langgraph.graph import END, StateGraph

from app.agents.dock_turn_checkpoint import write_dock_turn_projection
from app.agents.dock_turn_execute import dispatch_jobs_node, materialize_dispatches_node
from app.agents.dock_turn_state import (
    DockTurnState,
    SupervisorPassRecord,
    max_supervisor_passes,
)
from app.agents.graph_reference_resolver import (
    introduction_complete_for_project,
    resolve_graph_references,
)
from app.agents.turn_context import apply_resolved_refs_to_context, build_turn_context
from app.agents.turn_dispatch import resolve_turn_route
from app.agents.turn_journal import append_turn_effect
from app.db import get_store
from app.llm.schemas import WorkerRoute

_log = logging.getLogger("memex.v2.dock_graph")
_dock_checkpointer = MemorySaver()


def p1_scope_gate_node(state: DockTurnState) -> dict[str, Any]:
    """Record P1 scope flags before routing."""
    store = get_store()
    intro_ok = introduction_complete_for_project(store, state["project_id"])
    return {
        **state,
        "introduction_complete": intro_ok,
        "scope_blocked": not intro_ok,
    }


def build_turn_context_node(state: DockTurnState) -> dict[str, Any]:
    """Load briefing-backed routing context once per turn."""
    store = get_store()
    routing_context, _briefing = build_turn_context(
        store=store,
        project_id=state["project_id"],
        thread_id=state["thread_id"],
        ctx_json=dict(state.get("context_json") or {}),
    )
    return {**state, "routing_context": routing_context}


def resolve_references_node(state: DockTurnState) -> dict[str, Any]:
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
    )
    merged_context = apply_resolved_refs_to_context(routing_context, resolved)
    return {
        **state,
        "resolved_refs": resolved,
        "routing_context": merged_context,
    }


def supervisor_route_node(state: DockTurnState) -> dict[str, Any]:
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
    state: DockTurnState,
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


def _after_materialize(state: DockTurnState) -> Literal["dispatch_jobs", "finalize_turn"]:
    """Skip job enqueue when the graph already chose clarify."""
    if state.get("clarify"):
        return "finalize_turn"
    return "dispatch_jobs"


def finalize_turn_node(state: DockTurnState) -> dict[str, Any]:
    """Persist turn projection for session checkpoint / debug."""
    updated = dict(state)
    if not updated.get("turn_outcome"):
        updated["turn_outcome"] = "routed"
    write_dock_turn_projection(state["thread_id"], state=updated)
    return updated


def build_dock_turn_graph():
    """Compile the full dock turn LangGraph (through job dispatch)."""
    graph = StateGraph(DockTurnState)
    graph.add_node("p1_scope_gate", p1_scope_gate_node)
    graph.add_node("build_turn_context", build_turn_context_node)
    graph.add_node("resolve_references", resolve_references_node)
    graph.add_node("supervisor_route", supervisor_route_node)
    graph.add_node("materialize_dispatches", materialize_dispatches_node)
    graph.add_node("dispatch_jobs", dispatch_jobs_node)
    graph.add_node("finalize_turn", finalize_turn_node)

    graph.set_entry_point("p1_scope_gate")
    graph.add_edge("p1_scope_gate", "build_turn_context")
    graph.add_edge("build_turn_context", "resolve_references")
    graph.add_edge("resolve_references", "supervisor_route")
    graph.add_conditional_edges(
        "supervisor_route",
        _after_supervisor,
        {
            "resolve_references": "resolve_references",
            "materialize_dispatches": "materialize_dispatches",
        },
    )
    graph.add_conditional_edges(
        "materialize_dispatches",
        _after_materialize,
        {
            "dispatch_jobs": "dispatch_jobs",
            "finalize_turn": "finalize_turn",
        },
    )
    graph.add_edge("dispatch_jobs", "finalize_turn")
    graph.add_edge("finalize_turn", END)
    return graph.compile(checkpointer=_dock_checkpointer)


_compiled_dock_turn_graph = None


def get_compiled_dock_turn_graph():
    """Lazy singleton for the dock turn LangGraph."""
    global _compiled_dock_turn_graph
    if _compiled_dock_turn_graph is None:
        _compiled_dock_turn_graph = build_dock_turn_graph()
    return _compiled_dock_turn_graph


def invoke_dock_turn_graph(
    *,
    text: str,
    context_json: dict[str, Any],
    project_id: str,
    thread_id: str,
    turn_id: str,
) -> DockTurnState:
    """Run the full dock turn graph synchronously (plan + dispatch; no conversation LLM)."""
    initial: DockTurnState = {
        "text": text,
        "context_json": dict(context_json or {}),
        "project_id": project_id,
        "thread_id": thread_id,
        "turn_id": turn_id,
        "supervisor_pass": 0,
        "supervisor_history": [],
    }
    config = {"configurable": {"thread_id": f"dock-turn:{thread_id}:{turn_id}"}}
    final = get_compiled_dock_turn_graph().invoke(initial, config=config)
    _log.info(
        "dock_turn_complete thread_id=%s passes=%s outcome=%s jobs=%s",
        thread_id,
        final.get("supervisor_pass"),
        final.get("turn_outcome"),
        len(final.get("job_ids") or []),
    )
    return final


# Back-compat alias for tests
invoke_dock_routing = invoke_dock_turn_graph
get_compiled_dock_routing_graph = get_compiled_dock_turn_graph
build_dock_routing_graph = build_dock_turn_graph
