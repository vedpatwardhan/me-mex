"""Conversation-turn dispatch policy: when Supervisor routes may enqueue foreground workers."""

from __future__ import annotations

import asyncio
from typing import Any

from app.llm.schemas import SupervisorPlan, WorkerRoute


def needs_foreground_dispatch(decision: WorkerRoute) -> bool:
    """True when the decision requests dispatch of a non-conversation worker."""
    return bool(decision.dispatch and decision.worker != "conversation")


def resolve_turn_route(
    *,
    store,
    project_id: str,
    thread_id: str,
    effective: str,
    turn_context: dict[str, Any],
) -> tuple[SupervisorPlan, str, bool]:
    """Run Supervisor routing for one dock turn (sync; may invoke LLM/HTTP).

    Returns:
        ``(SupervisorPlan, effective, scope_blocked)`` — ``scope_blocked`` is always False
        (reserved for TurnState; dispatch is not suppressed when introduction is empty).
    """
    from app.agents.workers import route_intent

    _ = thread_id
    project = store.get_project(project_id)
    plan = route_intent(effective, turn_context, project, store=store)
    return plan, effective, False


async def resolve_turn_route_async(**kwargs):
    """Run ``resolve_turn_route`` off the asyncio event loop."""
    return await asyncio.to_thread(resolve_turn_route, **kwargs)
