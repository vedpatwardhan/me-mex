"""Deterministic graph reference resolution for dock turns (types 1, 2, 4, 5 partial)."""

from __future__ import annotations

from typing import Any

from app.agents.routing.context_preprocessor import project_scope_complete
from app.agents.session.session_plane import (
    load_ref_bindings_by_name,
    load_ref_node_ids,
    record_ref_bindings,
    record_ref_node_entries,
)
from app.agents.turn.state import ResolvedRefs, empty_resolved_refs
from app.agents.workers import _scorer_node
from app.config import settings
from app.db import Store, ToolContext
from app.errors import NotFoundError
from app.services.decision_scorer import ScorerNode, get_decision_scorer
from app.tools import link as link_tools


def _traversal_seeds(store: Store, project_id: str, seed_ids: list[str]) -> list[str]:
    """Internal BFS seeds (not user-provided): genesis plus resolved ids."""
    seeds: list[str] = []
    project = store.get_project(project_id)
    if project.genesis_node_id:
        seeds.append(project.genesis_node_id)
    for raw in seed_ids:
        sid = str(raw or "").strip()
        if sid and sid not in seeds:
            seeds.append(sid)
    return seeds[:8]


def _resolve_name_traversal(
    store: Store,
    project_id: str,
    name: str,
    seeds: list[str],
) -> str | None:
    """BFS + DecisionScorer from internal seeds to bind one display name."""
    name = (name or "").strip()
    if not name or not seeds:
        return None
    scorer = get_decision_scorer()
    query = ScorerNode(
        id="__name_query__",
        title=name,
        node_kind="GENE",
        gist=name,
        description=name,
    )
    visited: set[str] = set(seeds)
    current = seeds[0]
    top_k = max(1, settings.RETRIEVAL_TRAVERSAL_TOP_K)
    max_depth = settings.MAX_TRAVERSAL_DEPTH
    best_id: str | None = None
    best_score = -1.0

    for _ in range(max_depth):
        neighbor_ids = [n for n in store.neighbors(current) if n not in visited]
        if not neighbor_ids:
            break
        front = [_scorer_node(store, nid) for nid in neighbor_ids]
        probs = scorer.score(query, front)
        hop = sorted(probs.items(), key=lambda x: x[1], reverse=True)[:top_k]
        for nid, score in hop:
            if score > best_score:
                best_score = score
                best_id = nid
            if nid not in visited:
                visited.add(nid)
        if not hop:
            break
        current = hop[0][0]

    if best_id and name.lower() in (store.get_node(best_id).title or "").lower():
        return best_id
    if best_id and best_score >= 0.25:
        return best_id
    return None


def resolve_graph_references(
    *,
    store: Store,
    project_id: str,
    routing_context: dict[str, Any],
    extra_names: list[str] | None = None,
    thread_id: str = "",
    turn_id: str = "",
) -> ResolvedRefs:
    """Resolve UI selection, routing memory, symbols, and explicit names.

    Args:
        store: Graph store.
        project_id: Active project.
        routing_context: Turn routing context (may include selected_node_ids).
        extra_names: Additional names from Supervisor structured ``unresolved_names``.

    Returns:
        ``ResolvedRefs`` with merged node ids and any still-unresolved names.
    """
    out = empty_resolved_refs()
    memory = dict(routing_context.get("routing_memory") or {})
    out["routing_memory"] = memory

    ui = [str(x) for x in (routing_context.get("selected_node_ids") or []) if x]
    out["ui_selected"] = ui
    session_ids = load_ref_node_ids(thread_id) if thread_id else []
    node_ids: list[str] = list(dict.fromkeys([*ui, *session_ids]))

    project = store.get_project(project_id)
    if project.genesis_node_id:
        out["symbols"]["genesis"] = project.genesis_node_id

    names = [n.strip() for n in (extra_names or []) if (n or "").strip()]
    by_name: dict[str, str] = {}
    unresolved: list[str] = []
    ctx = ToolContext(project_id=project_id, thread_id="__resolve__", store=store)
    seeds = _traversal_seeds(store, project_id, node_ids)

    for name in names:
        hits = link_tools.search_nodes_keyword(ctx, query=name, limit=5).get("results") or []
        if len(hits) == 1:
            nid = str(hits[0]["id"])
            by_name[name] = nid
            node_ids.append(nid)
            continue
        if len(hits) > 1:
            exact = [h for h in hits if name.lower() == str(h.get("title") or "").lower()]
            if len(exact) == 1:
                nid = str(exact[0]["id"])
                by_name[name] = nid
                node_ids.append(nid)
                continue
        bound = _resolve_name_traversal(store, project_id, name, seeds)
        if bound:
            by_name[name] = bound
            node_ids.append(bound)
        else:
            unresolved.append(name)

    pass_by_name = dict(by_name)
    session_by_name = load_ref_bindings_by_name(thread_id) if thread_id else {}
    merged_by_name = {**session_by_name, **pass_by_name}
    out["by_name"] = merged_by_name
    out["unresolved_names"] = unresolved
    out["node_ids"] = list(dict.fromkeys([*node_ids, *merged_by_name.values()]))

    if thread_id and turn_id and pass_by_name:
        record_ref_bindings(thread_id, turn_id=turn_id, by_name=pass_by_name)
    if thread_id and turn_id and node_ids:
        ledger_rows: list[dict[str, str]] = []
        for nid in node_ids:
            try:
                node = store.get_node(str(nid))
            except NotFoundError:
                continue
            if node.project_id != project_id:
                continue
            ledger_rows.append({"id": node.id, "title": node.title[:180]})
        if ledger_rows:
            record_ref_node_entries(thread_id, turn_id=turn_id, nodes=ledger_rows)
    return out


def introduction_complete_for_project(store: Store, project_id: str) -> bool:
    """Whether P1 project scope is satisfied for graph writes."""
    project = store.get_project(project_id)
    return project_scope_complete(project.introduction)
