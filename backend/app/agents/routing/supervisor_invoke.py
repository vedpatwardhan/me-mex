"""Supervisor LLM invoke (dock turn). Prep lives in ``supervisor_prep``."""

from __future__ import annotations

import json
import logging
from typing import Any

from app.agents.routing.supervisor_prep import (
    supervisor_completion_floor,
    supervisor_human_payload,
    supervisor_max_tokens,
)
from app.agents.turn.context import TurnContext
from app.llm import get_chains
from app.llm.schemas import RouteTask, SupervisorPlan, WorkerRoute

_log = logging.getLogger("memex.v2.supervisor_invoke")


def supervisor_plan_on_invoke_failure(*, message: str | None = None) -> SupervisorPlan:
    """Safe plan when the Supervisor LLM call raises."""
    _ = message
    return SupervisorPlan(
        reply=None,
        tasks=[],
        source_error="supervisor_invoke_failed",
    )


def invoke_supervisor_route(
    text: str,
    turn_context: TurnContext,
    *,
    project: Any,
) -> SupervisorPlan:
    """One Supervisor LLM call; ``turn_context`` must already include ``prepare_supervisor_fields``."""
    intro = (project.introduction or "").strip()
    payload = json.dumps(
        supervisor_human_payload(text, turn_context),
        ensure_ascii=False,
    )
    try:
        plan: SupervisorPlan = get_chains().supervisor.invoke(
            {
                "text": text,
                "context": turn_context,
                "project_scope": intro if intro else "(empty)",
                "introduction": intro,
                "payload": payload,
                "supervisor_max_tokens": max(
                    supervisor_max_tokens(turn_context),
                    supervisor_completion_floor(),
                ),
            }
        )
    except Exception:  # noqa: BLE001 - routing failure must not swallow the conversation turn
        _log.exception("Supervisor routing failed; falling back to conversation-only")
        return supervisor_plan_on_invoke_failure()
    if plan.source_error:
        return plan
    return plan.model_copy(update={"source_error": None})


def plan_to_worker_route(task: RouteTask) -> WorkerRoute:
    """Materializer helper: one task row → ``WorkerRoute``."""
    return WorkerRoute.model_validate(task.model_dump())
