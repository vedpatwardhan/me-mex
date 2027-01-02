"""Supervisor conversation task → Conversation LLM utterance facts."""

from __future__ import annotations

from typing import Any

from app.agents.routing.supervisor_prep import plan_status_intent
from app.agents.turn.utterance_facts import job_status_utterance_facts
from app.llm.schemas import RouteTask, SupervisorPlan


def conversation_task_from_plan(plan: SupervisorPlan) -> RouteTask | None:
    """Return the mandatory non-dispatch conversation row, if present."""
    for task in plan.tasks:
        if task.worker == "conversation" and task.intent == "conversation" and not task.dispatch:
            return task
    return None


def supervisor_brief_from_task(task: RouteTask | None) -> str:
    if not task:
        return ""
    return (task.reply or task.content or "").strip()


def utterance_facts_from_turn_state(
    turn_state: dict[str, Any],
    *,
    thread_id: str,
    briefing: dict[str, Any],
) -> dict[str, Any]:
    """Build ``utterance_facts`` for ``astream_conversation_worker`` from ``turn_state``."""
    decision = SupervisorPlan.model_validate(turn_state.get("supervisor_decision") or {})
    conv_task = conversation_task_from_plan(decision)
    brief = supervisor_brief_from_task(conv_task)
    work_queue = list(turn_state.get("work_queue") or [])
    planned_workers = [
        str(row.get("worker_kind") or (row.get("decision") or {}).get("worker") or "")
        for row in work_queue
        if row.get("kind") in {"inline", "pending", "background"}
    ]
    planned_workers = [w for w in planned_workers if w and w != "conversation"]

    facts: dict[str, Any] = {
        "supervisor_brief": brief,
        "planned_workers": planned_workers,
        "job_ids": [str(j) for j in (turn_state.get("job_ids") or []) if j],
        "job_control_results": [
            jc for jc in (turn_state.get("job_control_results") or []) if not jc.get("error")
        ],
        "already_running": bool(turn_state.get("already_running")),
    }
    completion = ((turn_state.get("turn_context") or {}).get("planning_contract") or {}).get(
        "worker_completion"
    )
    if completion:
        facts["worker_completion"] = dict(completion)

    if plan_status_intent(decision):
        facts.update(
            job_status_utterance_facts(
                decision,
                thread_id=thread_id,
                briefing=briefing,
            )
        )
    return facts
