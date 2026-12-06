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

_SCOPE_ONBOARDING_HINTS = (
    "project",
    "scope",
    "robotics",
    "warehouse",
    "manipulation",
    "sim-to-real",
    "sim to real",
    "studies",
    "research",
    "focused on",
    "recursive",
)

_SCOPE_REVISION_HINTS = (
    "start over",
    "small fix",
    "correction",
    "not robotics",
    "project is",
    "say ",
    "replace",
    "actually focused",
)

_SCOPE_ACK_PHRASES = (
    "what is next",
    "what's next",
    "scope is done",
    "scope was approved",
    "scope proposal was approved",
)

_RETRIEVAL_HINTS = (
    "what relates",
    "highlight the",
    "subgraph",
    "in the graph",
    "knowledge graph",
)


def _substantive_scope_onboarding(text: str) -> bool:
    cleaned = (text or "").strip()
    if len(cleaned) >= 80:
        return True
    if len(cleaned) < 35:
        return False
    lower = cleaned.casefold()
    return any(hint in lower for hint in _SCOPE_ONBOARDING_HINTS)


def _scope_revision_message(text: str) -> bool:
    lower = (text or "").casefold()
    if any(phrase in lower for phrase in _SCOPE_ACK_PHRASES):
        return False
    return any(hint in lower for hint in _SCOPE_REVISION_HINTS)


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


def apply_p1_scope_routing(
    decision: WorkerRoute,
    *,
    introduction: str | None,
    effective_text: str,
    context_json: dict[str, Any] | None,
) -> tuple[WorkerRoute, str, bool]:
    """P1 gate: redirect write workers, dispatch substantive scope onboarding, clear blocked flag."""
    fields = (context_json or {}).get("custom_fields") or {}
    worker = prioritize_project_scope_until_complete(introduction, decision.worker, context_json)
    if worker != decision.worker:
        decision = decision.model_copy(
            update={
                "worker": worker,
                "intent": "scope_conversation",
                "dispatch": True,
            }
        )
    elif (
        not project_scope_complete(introduction)
        and decision.worker == "conversation"
        and not fields.get("force_gist_commit")
        and _substantive_scope_onboarding(effective_text)
    ) or (
        project_scope_complete(introduction)
        and decision.worker == "conversation"
        and not fields.get("force_gist_commit")
        and _scope_revision_message(effective_text)
    ):
        candidate = (decision.content or effective_text or "").strip()
        decision = decision.model_copy(
            update={
                "worker": "project_scope",
                "intent": "scope_conversation",
                "dispatch": True,
                "content": candidate[:2000] or None,
            }
        )
        worker = "project_scope"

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
    if (
        project_scope_complete(introduction)
        and worker == "conversation"
        and not decision.dispatch
        and any(hint in (effective_text or "").casefold() for hint in _RETRIEVAL_HINTS)
    ):
        decision = decision.model_copy(
            update={"worker": "retrieval", "intent": "retrieval", "dispatch": True}
        )
        worker = "retrieval"
    return decision, worker, scope_blocked
