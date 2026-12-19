"""LangGraph agent turn (Phase 1 headless + Phase 2 interactive primitives)."""

from __future__ import annotations

import logging
import operator
import os
from typing import Annotated, Any, TypedDict

from langgraph.checkpoint.memory import MemorySaver
from langgraph.graph import END, StateGraph

from app.agents import job_runtime, workers
from app.agents.context_preprocessor import (
    apply_custom_fields_to_text,
    apply_p1_scope_routing,
    crowded_hubs_for_supervisor,
    graph_candidates_for_supervisor,
)
from app.agents.jobs import job_from_worker_turn
from app.agents.turn_dispatch import normalize_link_decision
from app.db import ToolContext, get_store
from app.services.checkpoints import JsonCheckpointStore

_checkpointer = MemorySaver()
_log = logging.getLogger("memex.v2.graph")


class AgentState(TypedDict, total=False):
    """LangGraph state for one agent turn: routing, worker output, and job side-effects."""

    text: str
    effective_text: str
    context_json: dict
    project_id: str
    thread_id: str
    worker: str
    supervisor_decision: dict
    output: dict
    jobs: Annotated[list[dict[str, Any]], operator.add]
    scope_blocked: bool


def _supervisor(state: AgentState) -> AgentState:
    """Custom fields, P1 scope gate, and supervisor chain routing (04 §8)."""
    ctx = ToolContext(
        project_id=state["project_id"],
        thread_id=state["thread_id"],
        store=get_store(),
    )
    project = ctx.store.get_project(ctx.project_id)
    effective = apply_custom_fields_to_text(state["text"], state.get("context_json") or {})
    context = dict(state.get("context_json") or {})
    from app.agents.session_plane import build_routing_memory

    context["routing_memory"] = build_routing_memory(state["thread_id"])
    context["graph_candidates"] = graph_candidates_for_supervisor(ctx.store, ctx.project_id)
    context["reorg_hub_candidates"] = crowded_hubs_for_supervisor(ctx.store, ctx.project_id)
    context["scope_approval_pending"] = False
    decision = workers.route_intent(effective, context, project)
    decision, worker, scope_blocked = apply_p1_scope_routing(
        decision,
        introduction=project.introduction,
        effective_text=effective,
        context_json=context,
    )
    decision = normalize_link_decision(decision, context, utterance=effective)
    if decision.dispatch and decision.worker in {"gist", "intradoc"}:
        from app.agents.session_plane import record_routing_source
        from app.agents.source_reference import resolve_source_reference

        fields = context.get("custom_fields") or {}
        source = resolve_source_reference(
            effective,
            fields,
            selected_reference=decision.source_reference,
            selected_field=decision.source_field,
        )
        record_routing_source(
            state["thread_id"],
            worker=decision.worker,
            source_url=source.url,
            title=decision.title or fields.get("title"),
            root_id=fields.get("root_id"),
        )
    return {
        **state,
        "context_json": context,
        "effective_text": effective,
        "worker": worker,
        "supervisor_decision": decision.model_dump(),
        "scope_blocked": scope_blocked,
    }


def _worker_node(state: AgentState) -> AgentState:
    """Dispatch to the headless worker named by Supervisor (or background intradoc shortcut)."""
    ctx = ToolContext(
        project_id=state["project_id"],
        thread_id=state["thread_id"],
        store=get_store(),
    )
    text = state.get("effective_text") or state["text"]
    context = dict(state.get("context_json") or {})
    context["supervisor_decision"] = state.get("supervisor_decision") or {}
    w = state.get("worker", "conversation")
    fields = context.get("custom_fields") or {}
    resume_job_id = fields.get("resume_job_id")
    if resume_job_id:
        job = job_runtime.resume_job(str(resume_job_id))
        if job and job.get("output"):
            return {**state, "output": job["output"], "worker": "intradoc"}
    bg_intradoc = (
        fields.get("background_intradoc") == "1"
        or float(os.getenv("INTRADOC_BG_SLEEP_S", "0") or 0) > 0
    )
    if w == "intradoc" and bg_intradoc:
        job = job_runtime.start_background_intradoc(
            thread_id=state["thread_id"],
            ctx=ctx,
            text=text,
            context=context,
            worker_fn=workers.intradoc_worker,
        )
        return {
            **state,
            "output": {
                "reply": f"Deep read started in background (job {job['job_id']}).",
                "graph_write": False,
                "job_id": job["job_id"],
            },
            "worker": "intradoc",
        }
    if state.get("scope_blocked") and state.get("worker") != "project_scope":
        out = {
            "reply": "Set project scope first (unmute / P1 onboarding) before graph writes.",
            "graph_write": False,
        }
        return {**state, "output": out}

    if w == "gist":
        out = workers.gist_worker(ctx, text, context)
    elif w == "intradoc":
        out = workers.intradoc_worker(ctx, text, context)
    elif w == "link":
        out = workers.link_place_worker(ctx, context)
    elif w == "reorg":
        out = workers.reorg_recommend_worker(ctx)
    elif w == "retrieval":
        out = workers.retrieval_worker(ctx, text, context)
    elif w == "project_scope":
        out = workers.project_scope_worker(ctx, text, context=context)
    elif w == "scratch":
        out = workers.scratch_worker_with_context(ctx, text, context)
    elif w == "job_control":
        out = workers.job_control_worker(ctx, text, context)
    else:
        out = workers.conversation_worker(ctx, text, context=context)
    return {**state, "output": out}


def _hitl_gate(state: AgentState) -> AgentState:
    """Interrupt for reorg approval or apply ``resume_approval`` when the user approves."""
    out = state.get("output") or {}
    approval_id = out.get("approval_id")
    if not approval_id or out.get("approval_type") != "reorg":
        return state
    from langgraph.types import interrupt

    decision = interrupt(
        {
            "type": "approval",
            "approval_id": approval_id,
            "title": out.get("reply") or "Pending approval",
            "preview": out,
        }
    )
    action = "dismiss"
    if isinstance(decision, dict):
        action = decision.get("action", "dismiss")
    if action != "approve":
        from app.services.hitl_traces import log_hitl_action

        log_hitl_action(
            action="dismiss",
            approval_id=approval_id,
            thread_id=state["thread_id"],
            project_id=state["project_id"],
            approval_type=None,
        )
        return {**state, "output": {**out, "graph_write": False, "status": "dismissed"}}
    store = get_store()
    result = resume_approval(
        store=store,
        project_id=state["project_id"],
        thread_id=state["thread_id"],
        approval_id=approval_id,
        action="approve",
        context_json=state.get("context_json"),
    )
    return {
        **state,
        "output": {**out, **result, "graph_write": True, "status": "approved"},
    }


def _workflow_observer(state: AgentState) -> AgentState:
    """Record a lightweight job summary for workflow UI (skipped for job_control turns)."""
    out = state.get("output") or {}
    w = state.get("worker", "conversation")
    if w == "job_control":
        return {**state, "jobs": []}
    job = job_from_worker_turn(w, state.get("text", ""), out)
    return {**state, "jobs": [job]}


def build_graph(*, checkpointer=None):
    """Wire supervisor → worker → observer → HITL gate and compile with a checkpointer."""
    g = StateGraph(AgentState)
    g.add_node("supervisor", _supervisor)
    g.add_node("worker", _worker_node)
    g.add_node("hitl_gate", _hitl_gate)
    g.add_node("observer", _workflow_observer)
    g.set_entry_point("supervisor")
    g.add_edge("supervisor", "worker")
    g.add_edge("worker", "observer")
    g.add_edge("observer", "hitl_gate")
    g.add_edge("hitl_gate", END)
    cp = checkpointer if checkpointer is not None else _checkpointer
    return g.compile(checkpointer=cp)


_compiled = None


def get_compiled_graph():
    """Return a process-wide singleton compiled LangGraph agent."""
    global _compiled
    if _compiled is None:
        _compiled = build_graph()
    return _compiled


def run_agent_turn(
    *,
    store,
    project_id: str,
    thread_id: str,
    text: str,
    context_json: dict | None = None,
    checkpointer: JsonCheckpointStore | None = None,
) -> dict:
    """Run one synchronous agent turn and optionally mirror state into JSON checkpoints.

    Returns:
        Dict with worker name, reply, graph_write flag, details, and merged job list.
    """
    graph = get_compiled_graph()
    state: AgentState = {
        "text": text,
        "context_json": context_json or {},
        "project_id": project_id,
        "thread_id": thread_id,
        "jobs": [],
    }
    config = {"configurable": {"thread_id": thread_id}}
    graph.invoke(state, config=config)
    snap = graph.get_state(config)
    values = snap.values if snap and snap.values else {}
    out = values.get("output") or {}
    jobs = list(values.get("jobs") or []) + job_runtime.list_jobs(thread_id)
    if checkpointer:
        checkpoint_state = checkpointer.load(thread_id) or {}
        checkpoint_state.update(
            {
                "last_worker": values.get("worker"),
                "last_output": out,
                "jobs": jobs,
            }
        )
        checkpointer.save(thread_id, checkpoint_state)
    return {
        "worker": values.get("worker"),
        "reply": out.get("reply", ""),
        "graph_write": out.get("graph_write", False),
        "details": out,
        "jobs": jobs,
    }


def resume_approval(
    *,
    store,
    project_id: str,
    thread_id: str,
    approval_id: str,
    action: str,
    context_json: dict | None = None,
) -> dict:
    """Resolve a dock approval (placement, intradoc, reorg, gist, scope) and update jobs.

    Args:
        store: Persistence store.
        project_id: Active project id.
        thread_id: Conversation thread id.
        approval_id: Pending approval row id.
        action: ``approve`` or dismiss-style action strings.
        context_json: Optional turn context (e.g. ``turn_id`` for journal effects).

    Returns:
        Result dict with status, reply, and graph_write flags for the client.
    """
    from app.services.hitl_traces import append_hitl_label_trace, log_hitl_action
    from app.tools import reorg

    ctx = ToolContext(project_id=project_id, thread_id=thread_id, store=store)
    item = store.resolve_approval(approval_id, action)
    log_hitl_action(
        action=action,
        approval_id=approval_id,
        thread_id=thread_id,
        project_id=project_id,
        approval_type=item.approval_type,
    )
    if action != "approve":
        job_runtime.resolve_approval_job(thread_id, approval_id, action)
        return {
            "status": "dismissed",
            "approval_id": approval_id,
            "approval_type": item.approval_type,
            "graph_write": False,
            "reply": _approval_reply(item.approval_type, item.title, {}, action="dismiss"),
        }

    def _resolved(result: dict) -> dict:
        """Finalize runtime job state and enrich approval result metadata."""
        job_runtime.resolve_approval_job(thread_id, approval_id, action)
        from app.agents.session_plane import record_recent_graph_change

        record_recent_graph_change(
            store=store,
            project_id=project_id,
            thread_id=thread_id,
            operation=item.approval_type,
            payload=item.payload,
            result=result,
        )
        result.setdefault("status", "approved")
        result.setdefault("approval_id", approval_id)
        result.setdefault("approval_type", item.approval_type)
        result.setdefault("graph_write", True)
        result["reply"] = result.get("reply") or _approval_reply(
            item.approval_type,
            item.title,
            result,
        )
        return result

    from app.agents import artifact_commit

    payload = item.payload
    turn_id = (context_json or {}).get("turn_id")
    if item.approval_type == "placement":
        targets = [c[0] for c in payload.get("candidates", [])[:2]]
        append_hitl_label_trace(ctx, item, chosen_ids=targets)
        result = artifact_commit.apply_placement(
            ctx,
            payload=payload,
            thread_id=thread_id,
            turn_id=turn_id,
        )
        return _resolved(result)
    if item.approval_type == "intra_doc_staging":
        result = artifact_commit.apply_intra_doc_staging(
            ctx,
            payload=payload,
            context_json=context_json,
            thread_id=thread_id,
            turn_id=turn_id,
        )
        return _resolved(result)
    if item.approval_type == "reorg":
        append_hitl_label_trace(ctx, item)
        return _resolved(reorg.apply_reorg_plan(ctx, proposal_id=payload["proposal_id"]))
    if item.approval_type == "gist_root":
        return _resolved(
            artifact_commit.apply_gist_root(
                ctx,
                payload=payload,
                thread_id=thread_id,
                turn_id=turn_id,
            )
        )
    if item.approval_type == "project_scope":
        intro = payload.get("proposed_introduction") or payload.get("introduction") or ""
        result = artifact_commit.apply_project_scope(
            store=store,
            project_id=project_id,
            thread_id=thread_id,
            introduction=str(intro),
            turn_id=turn_id,
        )
        job_runtime.resolve_approval_job(thread_id, approval_id, action)
        return {
            **result,
            "status": "approved",
            "approval_id": approval_id,
            "approval_type": item.approval_type,
            "reply": _scope_approval_reply(str(intro)),
        }
    return _resolved({"status": "approved", "approval_id": approval_id})


def _scope_approval_reply(introduction: str) -> str:
    """Generate natural acknowledgement after project scope approval."""
    from app.agents.conversation_utterance import (
        EMERGENCY_FALLBACK,
        SCOPE_APPROVAL_EMERGENCY,
        UtteranceIntent,
        build_conversation_turn,
        invoke_conversation_utterance,
    )

    inp = build_conversation_turn(
        intent=UtteranceIntent.APPROVAL_ACK,
        user_message="The user approved the project scope.",
        briefing={},
        project_scope=introduction,
        utterance_facts={"approval_type": "project_scope", "action": "approve"},
    )
    try:
        text = invoke_conversation_utterance(inp, intent=UtteranceIntent.APPROVAL_ACK)
        if text and text != EMERGENCY_FALLBACK and "scope" in text.lower():
            return text
    except Exception:  # noqa: BLE001 - scope is committed before optional acknowledgement generation
        _log.exception("Scope approval acknowledgement generation failed")
    return SCOPE_APPROVAL_EMERGENCY


def _approval_reply(
    approval_type: str,
    title: str,
    result: dict,
    *,
    action: str = "approve",
) -> str:
    """Generate natural acknowledgement for a generic graph approval dismiss/approve."""
    from app.agents.conversation_utterance import (
        EMERGENCY_FALLBACK,
        UtteranceIntent,
        build_conversation_turn,
        invoke_conversation_utterance,
    )

    inp = build_conversation_turn(
        intent=UtteranceIntent.APPROVAL_ACK,
        user_message=f"The user {action}d a pending change.",
        briefing={},
        project_scope="",
        utterance_facts={
            "approval_type": approval_type,
            "title": title,
            "action": action,
            "result": {k: v for k, v in result.items() if k in {"status", "graph_write"}},
        },
    )
    try:
        reply = invoke_conversation_utterance(inp, intent=UtteranceIntent.APPROVAL_ACK)
        if reply and reply.casefold().strip(".! ") not in {"approved", "done", "success"}:
            return reply
    except Exception:  # noqa: BLE001 - graph write has completed; retain a natural fallback
        _log.exception("Approval acknowledgement generation failed for %s", approval_type)
    return EMERGENCY_FALLBACK


async def astream_agent_turn(
    *,
    project_id: str,
    thread_id: str,
    text: str,
    context_json: dict | None = None,
):
    """Yield dock SSE payloads from astream_events v3."""
    from app.agents.streaming import event_to_dock_payload
    from app.agents.turn_dispatch import is_dock_turn

    voice = is_dock_turn(context_json)
    graph = get_compiled_graph()
    state: AgentState = {
        "text": text,
        "context_json": context_json or {},
        "project_id": project_id,
        "thread_id": thread_id,
        "jobs": [],
    }
    config = {"configurable": {"thread_id": thread_id}}
    event_iter = await graph.astream_events(state, config=config, version="v3")
    async for ev in event_iter:
        payload = event_to_dock_payload(ev, dock_turn=voice)
        if payload:
            yield payload
    snap = await graph.aget_state(config)
    values = snap.values if snap else {}
    out = values.get("output") or {}
    yield {
        "type": "turn_end",
        "worker": values.get("worker"),
        "reply": out.get("reply", ""),
        "graph_write": out.get("graph_write", False),
        "details": out,
        "jobs": list(values.get("jobs") or []) + job_runtime.list_jobs(thread_id),
    }
