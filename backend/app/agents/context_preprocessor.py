"""Deterministic turn prep helpers (custom_fields, P1 scope gate)—used by supervisor graph node and voice dispatch."""

from __future__ import annotations

from typing import Any

from app.llm.schemas import WorkerRoute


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


def graph_candidates_for_supervisor(
    store, project_id: str, limit: int = 80
) -> list[dict[str, str]]:
    """Compact, project-local node identifiers for structured link-target resolution."""
    project = store.get_project(project_id)
    candidates = [
        node
        for node in store.list_nodes(project_id)
        if node.node_kind.value in {"ROOT", "INSIGHT", "CONCEPT_M"}
    ]
    candidates.sort(
        key=lambda node: (
            node.id != project.genesis_node_id,
            node.node_kind.value != "ROOT",
            node.title.casefold(),
        )
    )
    return [
        {"id": node.id, "title": node.title[:180], "node_kind": node.node_kind.value}
        for node in candidates[:limit]
    ]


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


def boost_scratch_utterance_routes(decision: WorkerRoute, text: str) -> WorkerRoute:
    """Deterministic scratch routes for explicit note/todo phrasing (dock e2e + voice)."""
    if decision.worker not in {"conversation"} or decision.dispatch:
        return decision
    stripped = (text or "").strip()
    lower = stripped.casefold()
    if lower.startswith("create todo:"):
        title = stripped.split(":", 1)[1].strip() or "ToDo"
        return WorkerRoute(
            worker="scratch",
            intent="create_todo",
            dispatch=True,
            title=title[:200],
        )
    if lower.startswith("create note:"):
        body = stripped.split(":", 1)[1].strip() or "Note"
        return WorkerRoute(
            worker="scratch",
            intent="create_note",
            dispatch=True,
            title=body[:120] or "Note",
            content=body,
        )
    return decision


def boost_scope_onboarding_route(
    introduction: str | None,
    decision: WorkerRoute,
    text: str,
) -> WorkerRoute:
    """When scope is unset, steer explicit scope declarations to ``project_scope``."""
    if decision.worker == "project_scope":
        return decision
    if decision.worker != "conversation" or decision.dispatch:
        return decision
    lower = (text or "").casefold()
    if project_scope_complete(introduction):
        revising = "project scope" in lower and any(
            marker in lower
            for marker in ("actually", "instead", "focused on", "correction", "revise", "update")
        )
        if not revising:
            return decision
    elif "project scope" not in lower and not lower.strip().startswith("save scope"):
        return decision
    body = (text or "").strip()
    return decision.model_copy(
        update={
            "worker": "project_scope",
            "intent": "scope_conversation",
            "dispatch": True,
            "content": body or decision.content,
            "reply": None,
        }
    )


def apply_p1_scope_routing(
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
