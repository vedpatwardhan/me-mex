"""Conversation-turn dispatch policy: when Supervisor routes may enqueue foreground workers."""

from __future__ import annotations

import asyncio
from typing import Any

from app.agents.jobs.job_chain_resolve import link_route_awaits_predecessor_root
from app.agents.routing.referenced_nodes import link_validation_candidate_map
from app.agents.routing.supervisor_invoke import plan_to_worker_route
from app.db import Store
from app.llm.schemas import RouteTask, SupervisorPlan, WorkerRoute


def needs_foreground_dispatch(
    decision: WorkerRoute,
    *,
    scope_blocked: bool = False,
) -> bool:
    """Decide if a routed worker should run from this conversation stream turn.

    Args:
        decision: Supervisor ``WorkerRoute`` with ``dispatch`` and ``worker``.
        scope_blocked: True when P1 scope gate blocked graph writes.

    Returns:
        True when the decision requests dispatch of a non-conversation worker.
    """
    return bool(not scope_blocked and decision.dispatch and decision.worker != "conversation")


def _valid_root_id(candidates: dict[str, dict[str, Any]], node_id: str | None) -> str | None:
    """Return ``node_id`` when it refers to a ROOT in referenced candidate rows.

    Args:
        candidates: Map of node id to supervisor graph candidate rows.
        node_id: Candidate ROOT id from fields or routing.

    Returns:
        The id string if valid ROOT, else None.
    """
    if not node_id:
        return None
    node_key = str(node_id)
    if candidates.get(node_key, {}).get("node_kind") == "ROOT":
        return node_key
    return None


def _resolved_root_ids(
    candidates: dict[str, dict[str, Any]],
    resolved_refs: dict[str, Any] | None,
) -> list[str]:
    """ROOT ids from ``resolved_refs.node_ids`` that appear in candidates."""
    roots: list[str] = []
    for node_id in (resolved_refs or {}).get("node_ids") or []:
        key = str(node_id)
        if candidates.get(key, {}).get("node_kind") == "ROOT" and key not in roots:
            roots.append(key)
    return roots


def _resolve_link_root_id(
    decision: WorkerRoute,
    *,
    candidates: dict[str, dict[str, Any]],
    fields: dict[str, Any],
    selected_ids: list[str],
    resolved_refs: dict[str, Any] | None = None,
) -> str | None:
    """Resolve link ROOT from Supervisor decision or a single UI-selected ROOT.

    Args:
        decision: Link ``WorkerRoute``.
        candidates: Graph candidates keyed by node id.
        fields: Dock custom fields.
        selected_ids: UI-selected node ids.
        resolved_refs: Pre-Supervisor resolution output (authoritative node ids).

    Returns:
        Resolved ROOT node id, or None when ambiguous or missing.
    """
    root_id = _valid_root_id(candidates, decision.root_id)
    if root_id:
        return root_id

    resolved_roots = _resolved_root_ids(candidates, resolved_refs)
    if len(resolved_roots) == 1:
        return resolved_roots[0]

    selected_roots = [
        node_id
        for node_id in selected_ids
        if candidates.get(node_id, {}).get("node_kind") == "ROOT"
    ]
    if len(selected_roots) == 1:
        return selected_roots[0]

    return None


def _link_clarification_message(
    candidates: dict[str, dict[str, Any]],
    current_source: dict[str, Any],
    utterance_roots: list[str],
) -> str:
    """User-facing text when link routing cannot pick a unique paper ROOT.

    Args:
        candidates: Graph candidates keyed by node id.
        current_source: ``routing_hints.current_source`` (may lack a ROOT).
        utterance_roots: ROOT ids that matched the utterance (may be empty).

    Returns:
        Clarification question string stored on ``source_error=link_resolution``.
    """
    if len(utterance_roots) > 1:
        titles = [
            str(candidates[node_id].get("title") or node_id) for node_id in utterance_roots[:5]
        ]
        joined = ", ".join(titles)
        return (
            f"More than one paper ROOT matches what you said ({joined}). "
            "Which one should I connect?"
        )

    roots = [
        str(node.get("title") or node_id)
        for node_id, node in candidates.items()
        if node.get("node_kind") == "ROOT"
    ]
    if roots:
        available = ", ".join(roots[:5])
        clarification = f"Which paper ROOT should I connect? Available ROOTs: {available}."
    else:
        clarification = "Which paper ROOT should I connect, and which graph node should it link to?"

    if current_source and not current_source.get("root_id"):
        in_flight = (current_source.get("title") or "").strip()
        if not in_flight:
            in_flight = "The source currently being summarized"
        clarification += (
            f" Note: {in_flight} does not have a ROOT in the graph yet; "
            "you can still connect an existing ROOT from the list."
        )
    return clarification


def _build_link_target_ids(
    decision: WorkerRoute,
    *,
    candidates: dict[str, dict[str, Any]],
    root_id: str,
    selected_ids: list[str],
) -> list[str]:
    """Collect non-ROOT link destination node ids from routing and UI selection.

    Args:
        decision: Link ``WorkerRoute`` with ``target_id`` / ``target_ids``.
        candidates: Graph candidates keyed by node id.
        root_id: Resolved paper ROOT id (excluded from targets).
        selected_ids: UI-selected node ids that may imply link targets.

    Returns:
        Deduplicated list of destination node ids for the link worker.
    """
    target_ids: list[str] = []
    if decision.root_id:
        misplaced = candidates.get(str(decision.root_id))
        if (
            misplaced
            and misplaced.get("node_kind") not in {"ROOT", "CONCEPT_I"}
            and str(decision.root_id) != root_id
        ):
            target_ids.append(str(decision.root_id))
    for target_id in decision.target_ids or []:
        node_id = str(target_id)
        if not node_id or node_id == root_id:
            continue
        node = candidates.get(node_id)
        if node and node.get("node_kind") in {"CONCEPT_I", "ROOT"}:
            continue
        if node_id not in target_ids:
            target_ids.append(node_id)

    if decision.target_id:
        target_id = str(decision.target_id)
        if target_id and target_id != root_id and target_id not in target_ids:
            node = candidates.get(target_id)
            if not node or node.get("node_kind") != "CONCEPT_I":
                target_ids.append(target_id)

    for node_id in selected_ids:
        if not node_id or node_id == root_id or node_id in target_ids:
            continue
        node = candidates.get(node_id)
        if node and node.get("node_kind") == "CONCEPT_I":
            continue
        if node:
            target_ids.append(node_id)
    return list(dict.fromkeys(target_ids))


def normalize_link_decision(
    decision: WorkerRoute,
    context: dict[str, Any],
    *,
    store: Store,
    project_id: str,
    utterance: str | None = None,
) -> WorkerRoute:
    """Validate Supervisor link root/target ids against referenced nodes only.

    On missing ROOT, either preserve chain-deferred link plans or downgrade to a
    conversation clarification route with ``source_error=link_resolution``.

    Args:
        decision: Incoming link ``WorkerRoute``.
        context: Routing context with ``resolved_refs``, fields, and selection.
        utterance: Effective user text (reserved for future disambiguation).
        store: Graph store for referenced row lookup (dock / job chain).
        project_id: Active project when ``store`` is set.

    Returns:
        Updated ``WorkerRoute``, or a conversation clarification replacement.
    """
    if decision.worker != "link" or decision.intent != "create_link":
        return decision

    candidates = link_validation_candidate_map(
        context,
        store=store,
        project_id=project_id,
    )
    resolved_refs = context.get("resolved_refs") or {}
    allowed_ids = set(resolved_refs.get("node_ids") or [])
    fields = context.get("custom_fields") or {}
    hints = context.get("routing_hints") or {}
    current_source = hints.get("current_source") or {}
    selected_ids = [str(node_id) for node_id in (context.get("selected_node_ids") or [])]

    root_id = _resolve_link_root_id(
        decision,
        candidates=candidates,
        fields=fields,
        selected_ids=selected_ids,
        resolved_refs=resolved_refs,
    )

    target_ids = _build_link_target_ids(
        decision,
        candidates=candidates,
        root_id=root_id or "",
        selected_ids=selected_ids,
    )
    if allowed_ids:
        if root_id and root_id not in allowed_ids:
            root_id = None
        target_ids = [tid for tid in target_ids if tid in allowed_ids]

    if root_id:
        return decision.model_copy(update={"root_id": root_id, "target_ids": target_ids})

    if link_route_awaits_predecessor_root(decision) and target_ids:
        return decision.model_copy(
            update={
                "root_id": None,
                "target_ids": target_ids,
                "dispatch": decision.dispatch,
            }
        )

    clarification = _link_clarification_message(candidates, current_source, [])
    return decision.model_copy(
        update={
            "worker": "conversation",
            "intent": "conversation",
            "dispatch": False,
            "root_id": None,
            "target_ids": None,
            "source_error": "link_resolution",
            "content": clarification,
        }
    )


def resolve_turn_route(
    *,
    store,
    project_id: str,
    thread_id: str,
    effective: str,
    turn_context: dict[str, Any],
) -> tuple[SupervisorPlan, str, bool]:
    """Run Supervisor routing for one dock turn (sync; may invoke LLM/HTTP).

    Called from ``supervisor_route_node`` with the same ``turn_context`` object that
    reference resolve already mutated. ``effective`` is post-``apply_custom_fields_to_text``.

    Returns:
        ``(SupervisorPlan, effective, scope_blocked)`` for graph state / materializer.
    """
    from app.agents.routing.context_preprocessor import apply_project_scope_plan
    from app.agents.workers import route_intent

    # Reserved for callers (graph passes session id); routing does not read thread state here yet.
    _ = thread_id

    project = store.get_project(project_id)

    # Caller-supplied ``effective`` text (with custom fields) and ``turn_context`` (dock state).
    plan = route_intent(effective, turn_context, project, store=store)

    # Bind link targets to store ids (menu + resolved_refs) per link row; may set source_error → clarify.
    updated_tasks: list[RouteTask] = []
    for task in plan.tasks:
        if task.worker == "link" and task.intent == "create_link":
            route = normalize_link_decision(
                plan_to_worker_route(task),
                turn_context,
                utterance=effective,
                store=store,
                project_id=project_id,
            )
            if route.source_error == "link_resolution":
                return (
                    SupervisorPlan(
                        reply=None,
                        tasks=[],
                        source_error="link_resolution",
                    ),
                    effective,
                    False,
                )
            updated_tasks.append(RouteTask.model_validate(route.model_dump()))
        else:
            updated_tasks.append(task)
    plan = plan.model_copy(update={"tasks": updated_tasks})

    # P1: redirect write tasks to project_scope when introduction unset (no utterance matching).
    plan, _worker, scope_blocked = apply_project_scope_plan(
        plan,
        introduction=project.introduction,
        effective_text=effective,
        context_json=turn_context,
    )
    return plan, effective, scope_blocked


async def resolve_turn_route_async(**kwargs):
    """Run ``resolve_turn_route`` off the asyncio event loop.

    Args:
        **kwargs: Forwarded to ``resolve_turn_route`` (store, ids, effective, context).

    Returns:
        Same tuple as ``resolve_turn_route``: decision, effective utterance, scope flag.
    """
    return await asyncio.to_thread(resolve_turn_route, **kwargs)
