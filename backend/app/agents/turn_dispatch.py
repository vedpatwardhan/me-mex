"""Dock-turn dispatch policy: foreground worker dispatch when dock_turn is set."""

from __future__ import annotations

import asyncio
from typing import Any

from app.agents.job_chain_resolve import link_route_awaits_predecessor_root
from app.errors import NotFoundError
from app.llm.schemas import WorkerRoute


def is_dock_turn(context_json: dict[str, Any] | None) -> bool:
    if not context_json:
        return False
    if context_json.get("dock_turn") is True:
        return True
    return str(context_json.get("dock_turn", "")).lower() in ("1", "true", "yes")


def needs_foreground_dispatch(
    decision: WorkerRoute,
    *,
    dock_turn: bool,
    scope_blocked: bool = False,
) -> bool:
    return bool(
        dock_turn and not scope_blocked and decision.dispatch and decision.worker != "conversation"
    )


def _valid_root_id(candidates: dict[str, dict[str, Any]], node_id: str | None) -> str | None:
    if not node_id:
        return None
    node_key = str(node_id)
    if candidates.get(node_key, {}).get("node_kind") == "ROOT":
        return node_key
    return None


def _root_ids_in_target_list(
    target_ids: list[str] | None,
    candidates: dict[str, dict[str, Any]],
) -> list[str]:
    roots: list[str] = []
    for raw_id in target_ids or []:
        node_id = str(raw_id)
        if candidates.get(node_id, {}).get("node_kind") == "ROOT":
            roots.append(node_id)
    return roots


def _swap_recover_root_id(
    decision: WorkerRoute,
    candidates: dict[str, dict[str, Any]],
) -> str | None:
    roots_in_targets = _root_ids_in_target_list(decision.target_ids, candidates)
    if len(roots_in_targets) == 1:
        return roots_in_targets[0]
    explicit = _valid_root_id(candidates, decision.root_id)
    if explicit:
        return None
    if decision.root_id and len(roots_in_targets) == 1:
        return roots_in_targets[0]
    return None


def _resolve_link_root_id(
    decision: WorkerRoute,
    *,
    candidates: dict[str, dict[str, Any]],
    fields: dict[str, Any],
    selected_ids: list[str],
    current_source: dict[str, Any],
    focus_root: dict[str, Any],
    utterance: str | None,
) -> str | None:
    root_id = _valid_root_id(candidates, fields.get("root_id"))
    if root_id:
        return root_id

    root_id = _valid_root_id(candidates, decision.root_id)
    if root_id:
        return root_id

    selected_roots = [
        node_id
        for node_id in selected_ids
        if candidates.get(node_id, {}).get("node_kind") == "ROOT"
    ]
    if len(selected_roots) == 1:
        return selected_roots[0]

    current_root_id = _valid_root_id(candidates, current_source.get("root_id"))
    if current_root_id:
        return current_root_id

    swap_root = _swap_recover_root_id(decision, candidates)
    if swap_root:
        return swap_root

    unrooted_current = bool(current_source and not current_source.get("root_id"))
    if not unrooted_current:
        focus_root_id = _valid_root_id(candidates, focus_root.get("id"))
        if focus_root_id:
            return focus_root_id

        graph_roots = [
            node_id for node_id, node in candidates.items() if node.get("node_kind") == "ROOT"
        ]
        if len(graph_roots) == 1:
            return graph_roots[0]

    return None


def _link_clarification_message(
    candidates: dict[str, dict[str, Any]],
    current_source: dict[str, Any],
    utterance_roots: list[str],
) -> str:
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
    utterance: str | None = None,
) -> WorkerRoute:
    """Validate Supervisor-selected link IDs and fill a missing source from structured focus."""
    if decision.worker != "link" or decision.intent != "link":
        return decision

    candidates = {
        str(node.get("id")): node
        for node in (context.get("graph_candidates") or [])
        if node.get("id")
    }
    fields = context.get("custom_fields") or {}
    memory = context.get("routing_memory") or {}
    current_source = memory.get("current_source") or {}
    focus_root = memory.get("focus_root") or {}
    selected_ids = [str(node_id) for node_id in (context.get("selected_node_ids") or [])]

    root_id = _resolve_link_root_id(
        decision,
        candidates=candidates,
        fields=fields,
        selected_ids=selected_ids,
        current_source=current_source,
        focus_root=focus_root,
        utterance=utterance,
    )

    target_ids = _build_link_target_ids(
        decision,
        candidates=candidates,
        root_id=root_id or "",
        selected_ids=selected_ids,
    )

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
    text: str,
    context_json: dict[str, Any],
) -> tuple[WorkerRoute, str, bool]:
    from app.agents.context_preprocessor import (
        apply_custom_fields_to_text,
        apply_p1_scope_routing,
        graph_candidates_for_supervisor,
    )
    from app.agents.routing_payload import needs_full_graph_candidates
    from app.agents.workers import route_intent

    project = store.get_project(project_id)
    effective = apply_custom_fields_to_text(text, context_json or {})
    routing_context = dict(context_json or {})
    cap = 80 if needs_full_graph_candidates(routing_context) else 15
    candidates = routing_context.get("graph_candidates") or graph_candidates_for_supervisor(
        store, project_id, limit=cap
    )
    memory = routing_context.get("routing_memory") or {}
    current_source = memory.get("current_source") or {}
    focus_root = memory.get("focus_root") or {}
    focused_id = str(current_source.get("root_id") or focus_root.get("id") or "")
    if focused_id and not any(node.get("id") == focused_id for node in candidates):
        try:
            focused_node = store.get_node(focused_id)
        except (
            NotFoundError
        ):  # Stale focus references are ignored; validation will request clarification.
            focused_node = None
        if focused_node and focused_node.project_id == project_id:
            candidates.append(
                {
                    "id": focused_node.id,
                    "title": focused_node.title[:180],
                    "node_kind": focused_node.node_kind.value,
                }
            )
    routing_context["graph_candidates"] = candidates
    routing_context["scope_approval_pending"] = False
    from app.agents.job_chain_resolve import augment_link_chain_route

    decision = route_intent(effective, routing_context, project)
    if decision.worker == "link" and decision.intent == "link":
        session_jobs = list((routing_context.get("session_state") or {}).get("active_jobs") or [])
        decision = augment_link_chain_route(decision, session_jobs, effective_text=effective)
    decision = normalize_link_decision(decision, routing_context, utterance=effective)
    decision, _worker, scope_blocked = apply_p1_scope_routing(
        decision,
        introduction=project.introduction,
        effective_text=effective,
        context_json=context_json,
    )
    return decision, effective, scope_blocked


async def resolve_turn_route_async(**kwargs):
    """Run synchronous routing and its HTTP-backed Supervisor off the event loop."""
    return await asyncio.to_thread(resolve_turn_route, **kwargs)
