"""Single Supervisor LLM routing invoke (dock turn)."""

from __future__ import annotations

import json
import logging
from typing import Any

from app.agents.routing.supervisor_human_payload import supervisor_human_payload
from app.agents.routing.supervisor_routing_budget import (
    supervisor_completion_floor,
    supervisor_max_tokens,
)
from app.agents.turn.context import TurnContext
from app.llm import get_chains
from app.llm.schemas import WorkerRoute

_log = logging.getLogger("memex.v2.supervisor_invoke")


def parse_supervisor_invoke_result(result: Any) -> WorkerRoute:
    """Normalize Supervisor chain output into a ``WorkerRoute`` with cleared source errors."""
    if isinstance(result, WorkerRoute):
        return result.model_copy(update={"source_error": None})
    return WorkerRoute(
        worker="conversation",
        intent="conversation",
        dispatch=False,
        source_error="supervisor_invoke_failed",
        content="I couldn't interpret the routing plan for this turn. Please try again.",
    )


def supervisor_route_on_invoke_failure() -> WorkerRoute:
    """Return a safe conversation-only route when the Supervisor LLM call raises."""
    return WorkerRoute(
        worker="conversation",
        intent="conversation",
        dispatch=False,
        source_error="supervisor_invoke_failed",
        content="Routing is temporarily unavailable. Please try again.",
    )


def invoke_supervisor_route(
    text: str,
    turn_context: TurnContext,
    *,
    project: Any,
    routing_binding: dict[str, Any],
) -> WorkerRoute:
    """One Supervisor LLM call; ``turn_context`` must already include ``prepare_supervisor_fields``."""
    intro = (project.introduction or "").strip()
    payload = json.dumps(
        supervisor_human_payload(text, turn_context, routing_binding),
        ensure_ascii=False,
    )
    try:
        result = get_chains().supervisor.invoke(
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
        return supervisor_route_on_invoke_failure()
    return parse_supervisor_invoke_result(result)
