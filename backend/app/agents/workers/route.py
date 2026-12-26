"""Supervisor routing entry (prep → LLM)."""

from __future__ import annotations

from typing import Any

from app.agents.routing.supervisor_invoke import invoke_supervisor_route
from app.agents.routing.supervisor_prep import prepare_supervisor_fields
from app.db import Store
from app.llm.schemas import SupervisorPlan


def route_intent(
    text: str,
    turn_context: dict,
    project: Any,
    *,
    store: Store,
) -> SupervisorPlan:
    """Supervisor prep then one LLM call → ``SupervisorPlan`` (``reply`` + ``tasks``).

    Entry point for one dock turn before ``dispatch_materializer`` expands ``tasks``.
    ``store`` is reserved for API symmetry with callers; routing reads ``turn_context`` only.
    """
    _ = store
    prepare_supervisor_fields(turn_context, project, store=store)
    return invoke_supervisor_route(text, turn_context, project=project)
