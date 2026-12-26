"""Supervisor routing entry (prep → LLM → reconcile)."""

from __future__ import annotations

from typing import Any

from app.agents.routing.dispatch_materializer import ordered_field_references
from app.agents.routing.source_reference import resolve_source_reference
from app.agents.routing.supervisor_invoke import invoke_supervisor_route, plan_to_worker_route
from app.agents.routing.supervisor_prep import (
    apply_intradoc_staging_protocol,
    prepare_supervisor_fields,
)
from app.db import Store
from app.llm.schemas import INGEST_SOURCE_INTENTS, RouteTask, SupervisorPlan, WorkerRoute


def _route_needs_source(intent: str, *, content: str | None, fields: dict) -> bool:
    if intent not in INGEST_SOURCE_INTENTS:
        return False
    return not (intent == "create_gist" and (content or fields.get("gist")))


def reconcile_supervisor_source_fields(
    decision: WorkerRoute,
    *,
    text: str,
    fields: dict,
) -> WorkerRoute:
    """Align Supervisor source_field/source_reference with resolved links and raw_text rules.

    Args:
        decision: Parsed Supervisor route before workers run.
        text: User utterance used for reference resolution.
        fields: Turn custom_fields (urls, raw_text, gist, etc.).

    Returns:
        A copy of ``decision`` with ``source_reference`` / ``source_error`` updated.
    """
    needs_source = _route_needs_source(
        decision.intent,
        content=decision.content,
        fields=fields,
    )
    has_raw_source = bool(str(fields.get("raw_text") or "").strip())

    url_rows = ordered_field_references(fields)
    if len(url_rows) >= 2 and decision.worker == "conversation":
        return decision.model_copy(update={"source_error": None})

    source = resolve_source_reference(
        text,
        fields,
        selected_reference=decision.source_reference,
        selected_field=decision.source_field,
    )
    if source.error:
        return decision.model_copy(update={"source_reference": None, "source_error": source.error})
    if source.url:
        return decision.model_copy(update={"source_reference": source.url})
    if needs_source and not has_raw_source:
        return decision.model_copy(
            update={
                "source_error": (
                    "The selected source field doesn't contain a readable link or arXiv ID."
                )
            }
        )
    return decision


def reconcile_supervisor_plan(
    plan: SupervisorPlan,
    *,
    text: str,
    fields: dict,
) -> SupervisorPlan:
    """Run ``reconcile_supervisor_source_fields`` on each ``tasks`` row."""
    if not plan.tasks:
        return plan
    tasks: list[RouteTask] = []
    for task in plan.tasks:
        route = reconcile_supervisor_source_fields(
            plan_to_worker_route(task),
            text=text,
            fields=fields,
        )
        tasks.append(RouteTask.model_validate(route.model_dump()))
    return plan.model_copy(update={"tasks": tasks})


def route_intent(
    text: str,
    turn_context: dict,
    project: Any,
    *,
    store: Store,
) -> SupervisorPlan:
    """Choose worker/intent: Supervisor prep → LLM → staging normalize → source reconcile.

    Entry point for one dock turn before ``dispatch_materializer`` expands ``tasks``.
    ``text`` is the effective utterance (custom fields already merged by the turn graph).
    ``turn_context`` is the mutable TurnContext bag (session, resolved_refs, custom_fields, …).
    """
    fields = turn_context.get("custom_fields") or {}

    # 1) Prep: scope status + planning_contract on turn_context (link_target_rows set at resolve).
    prepare_supervisor_fields(turn_context, project)

    # 2) Single Supervisor LLM call → ``SupervisorPlan`` (``reply`` + ``tasks``, sources, …).
    plan = invoke_supervisor_route(text, turn_context, project=project)

    # 3) Post-LLM rule: pasted raw_text + exactly one selected paper ROOT → intradoc rows use inline
    #    text; drop source_reference so workers do not try to fetch a URL field instead.
    plan = apply_intradoc_staging_protocol(plan, turn_context, store=store, project_id=project.id)

    # 4) Fast fail when a single ingest task names no field, link, or paste.
    has_raw_source = bool(str(fields.get("raw_text") or "").strip())
    if len(plan.tasks) == 1:
        task = plan.tasks[0]
        needs_source = _route_needs_source(
            task.intent,
            content=task.content,
            fields=fields,
        )
        if needs_source and not (task.source_reference or task.source_field or has_raw_source):
            return plan.model_copy(
                update={
                    "source_error": (
                        "I couldn't identify which supplied source to use. "
                        "Please select or resend its link."
                    )
                }
            )

    # 5) Validate / normalize source_reference per task (see ``reconcile_supervisor_plan``).
    return reconcile_supervisor_plan(plan, text=text, fields=fields)
