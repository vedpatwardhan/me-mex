"""Deterministic turn prep helpers (custom_fields, P1 scope gate).

``apply_custom_fields_to_text`` runs once per dock turn in ``invoke_turn_graph``. The canonical
packet is ``TurnState.turn_context``; ``resolve_turn_route`` receives that object by reference.
"""

from __future__ import annotations

from typing import Any

from app.llm.schemas import RouteTask, SupervisorPlan, WorkerRoute


def apply_custom_fields_to_text(text: str, context_json: dict[str, Any] | None) -> str:
    """Append authoritative custom field values when present (02 §3)."""
    if not context_json:
        return text
    fields = context_json.get("custom_fields") or {}
    if not isinstance(fields, dict) or not fields:
        return text
    parts = [text.strip()] if text and text.strip() else []
    for key, value in fields.items():
        if value is None or value == "":
            continue
        parts.append(f"{key}={value}")
    return "\n".join(parts)


def project_scope_complete(introduction: str | None) -> bool:
    return bool((introduction or "").strip())


def graph_candidate_row(node) -> dict[str, str]:
    """One Supervisor link-menu row for a store node."""
    return {
        "id": node.id,
        "title": node.title[:180],
        "node_kind": node.node_kind.value,
    }


def crowded_hubs_for_supervisor(
    store,
    project_id: str,
    *,
    min_degree: int = 8,
    limit: int = 5,
) -> list[dict[str, int | str]]:
    """High-degree nodes for reorg routing (graph structure only, not utterance matching)."""
    rows: list[dict[str, int | str]] = []
    for node in store.list_nodes(project_id):
        degree = store.degree(node.id)
        if degree < min_degree:
            continue
        rows.append(
            {
                "id": node.id,
                "title": node.title[:120],
                "node_kind": node.node_kind.value,
                "degree": degree,
            }
        )
    rows.sort(key=lambda row: int(row["degree"]), reverse=True)
    return rows[:limit]


def block_graph_writes_without_scope(introduction: str | None, worker: str) -> bool:
    """True when write workers must be blocked until P1 scope saved (04 §7)."""
    write_workers = {"gist", "intradoc", "link", "reorg"}
    if worker not in write_workers:
        return False
    return not project_scope_complete(introduction)


_DIALOGUE_WORKERS = frozenset({"conversation", "scratch"})


def prioritize_project_scope_until_complete(
    introduction: str | None,
    worker: str,
    context_json: dict[str, Any] | None,
) -> str:
    """Force P1 scope gate for graph writes; keep supervisor dialogue routes (04 §7, 06 P1)."""
    if project_scope_complete(introduction):
        return worker
    fields = (context_json or {}).get("custom_fields") or {}
    if fields.get("resume_job_id"):
        return worker
    if fields.get("force_project_scope"):
        return "project_scope"
    if worker in _DIALOGUE_WORKERS:
        return worker
    if block_graph_writes_without_scope(introduction, worker):
        return "project_scope"
    return worker


def apply_project_scope_routing(
    decision: WorkerRoute,
    *,
    introduction: str | None,
    effective_text: str,
    context_json: dict[str, Any] | None,
) -> tuple[WorkerRoute, str, bool]:
    """P1 gate: redirect write workers when project scope is unset (no utterance routing)."""
    _ = effective_text
    worker = prioritize_project_scope_until_complete(introduction, decision.worker, context_json)
    if worker != decision.worker:
        decision = decision.model_copy(
            update={
                "worker": worker,
                "intent": "scope_conversation",
                "dispatch": True,
            }
        )

    scope_blocked = block_graph_writes_without_scope(introduction, worker)
    if scope_blocked:
        worker = "project_scope"
        decision = decision.model_copy(
            update={
                "worker": worker,
                "intent": "scope_conversation",
                "dispatch": True,
            }
        )
        scope_blocked = False
    return decision, worker, scope_blocked


def apply_project_scope_plan(
    plan: SupervisorPlan,
    *,
    introduction: str | None,
    effective_text: str,
    context_json: dict[str, Any] | None,
) -> tuple[SupervisorPlan, str, bool]:
    """P1 gate on each task when project scope is unset (no utterance routing)."""
    _ = effective_text
    if not plan.tasks:
        return plan, "conversation", False

    new_tasks: list[RouteTask] = []
    for task in plan.tasks:
        worker = prioritize_project_scope_until_complete(introduction, task.worker, context_json)
        if worker != task.worker:
            new_tasks.append(
                task.model_copy(
                    update={
                        "worker": worker,
                        "intent": "scope_conversation",
                        "dispatch": True,
                    }
                )
            )
        elif block_graph_writes_without_scope(introduction, task.worker):
            new_tasks.append(
                task.model_copy(
                    update={
                        "worker": "project_scope",
                        "intent": "scope_conversation",
                        "dispatch": True,
                    }
                )
            )
        else:
            new_tasks.append(task)

    primary = new_tasks[0].worker
    return plan.model_copy(update={"tasks": new_tasks}), primary, False
