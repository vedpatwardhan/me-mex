"""Retrieval worker — graph traversal and highlights."""

from __future__ import annotations

from typing import Any

from app.agents.turn.context import dispatch_user_text
from app.agents.workers._support import _job_checkpoint, _scorer_node
from app.config import settings
from app.db import Store, ToolContext
from app.errors import NotFoundError
from app.llm import get_chains
from app.services.decision_scorer import ScorerNode, get_decision_scorer
from app.services.decision_trace_context import decision_trace_scope
from app.tools import link

_RETRIEVAL_QUERY_MAX_CHARS = 3000


def retrieval_query_text(context: dict[str, Any], utterance: str) -> str:
    """Session summary + current utterance for DecisionScorer (bounded)."""
    user_now = (utterance or dispatch_user_text(context) or "").strip()
    hints = context.get("routing_hints") or {}
    summary = (hints.get("summary") or "").strip()
    if summary and user_now:
        text = f"Session: {summary}\n\nUser now: {user_now}"
    elif user_now:
        text = user_now
    elif summary:
        text = f"Session: {summary}"
    else:
        text = ""
    return text[:_RETRIEVAL_QUERY_MAX_CHARS]


def retrieval_scorer_query(context: dict[str, Any], utterance: str) -> ScorerNode:
    """Fixed query node for the whole retrieval traversal."""
    full = retrieval_query_text(context, utterance)
    title = (utterance or dispatch_user_text(context) or full or "retrieval")[:200]
    return ScorerNode(
        id="__retrieval_query__",
        title=title,
        node_kind="GENE",
        description=full or title,
    )


def retrieval_seed_ids(
    context: dict[str, Any],
    store: Store,
    project_id: str,
) -> list[str]:
    """UI pins and current-turn binds only (not full ledger / merged selection)."""
    resolved = context.get("resolved_refs") or {}
    raw_ids: list[str] = []
    for nid in resolved.get("ui_selected") or []:
        if nid:
            raw_ids.append(str(nid))
    for nid in (resolved.get("bindings_this_turn") or {}).values():
        if nid:
            raw_ids.append(str(nid))

    seeds: list[str] = []

    def _project_node_id(nid: str) -> str | None:
        try:
            node = store.get_node(nid)
        except NotFoundError:
            return None
        if node.project_id != project_id:
            return None
        return node.id

    seen: set[str] = set()
    for raw in raw_ids:
        sid = _project_node_id(raw.strip())
        if sid and sid not in seen:
            seen.add(sid)
            seeds.append(sid)

    if seeds:
        return seeds

    proj = store.get_project(project_id)
    genesis = proj.genesis_node_id or None
    if genesis:
        gid = _project_node_id(str(genesis).strip())
        if gid:
            return [gid]
    return []


def retrieval_expand_bfs(
    ctx: ToolContext,
    *,
    project_id: str,
    seed_ids: list[str],
    query: ScorerNode,
    context: dict[str, Any],
) -> list[str]:
    """Multi-frontier BFS from seeds; return related node ids (excludes seeds)."""
    if not seed_ids:
        return []

    store = ctx.store
    scorer = get_decision_scorer()
    max_depth = settings.MAX_TRAVERSAL_DEPTH
    top_k = max(1, settings.RETRIEVAL_TRAVERSAL_TOP_K)
    max_nodes = settings.RETRIEVAL_MAX_NODES_SCORED
    min_score = settings.RETRIEVAL_MIN_SCORE
    seed_set = set(seed_ids)

    def _project_node_id(nid: str) -> str | None:
        try:
            node = store.get_node(nid)
        except NotFoundError:
            return None
        if node.project_id != project_id:
            return None
        return node.id

    visited: set[str] = set()
    nodes_scored = 0
    expand: list[str] = []
    expand_seen: set[str] = set()
    frontier: list[str] = list(seed_ids)
    depth = 0

    while frontier:
        _job_checkpoint(context)
        batch: list[str] = []
        for nid in frontier:
            if nid in visited:
                continue
            if _project_node_id(nid) is None:
                continue
            batch.append(nid)
        if not batch:
            break
        remaining = max_nodes - nodes_scored
        if remaining <= 0:
            break
        if len(batch) > remaining:
            batch = batch[:remaining]

        visited.update(batch)
        nodes_scored += len(batch)
        front = [_scorer_node(store, nid) for nid in batch]
        with decision_trace_scope(ctx, "retrieval_expand"):
            probs = scorer.score(query, front)

        for nid, score in probs.items():
            if score >= min_score and nid not in seed_set and nid not in expand_seen:
                expand_seen.add(nid)
                expand.append(nid)

        if depth >= max_depth:
            break

        hop_ranked = sorted(probs.items(), key=lambda item: item[1], reverse=True)
        expand_from = [nid for nid, _ in hop_ranked[:top_k]]

        next_frontier: list[str] = []
        seen_next: set[str] = set()
        for eid in expand_from:
            for nid in store.neighbors(eid):
                if nid in visited or nid in seen_next:
                    continue
                if _project_node_id(nid) is None:
                    continue
                seen_next.add(nid)
                next_frontier.append(nid)

        frontier = next_frontier
        depth += 1

    return expand


def retrieval_worker(ctx: ToolContext, text: str, context: dict) -> dict:
    """Traverse the graph from seed nodes and highlight related nodes (link + retrieval LLM).

    Seeds: ``resolved_refs.ui_selected`` and ``bindings_this_turn`` (Genesis if none).
    DecisionScorer query: session summary + user utterance for all hops.

    Args:
        ctx: Tool execution context.
        text: User question guiding traversal and summary.
        context: Turn dispatch snapshot (``resolved_refs``, ``routing_hints``, …).

    Returns:
        Reply text, ``highlight`` node ids; ``graph_write`` is always False.
    """
    _job_checkpoint(context)
    seed_ids = retrieval_seed_ids(context, ctx.store, ctx.project_id)
    if not seed_ids:
        return {"reply": "Graph empty.", "graph_write": False}

    query = retrieval_scorer_query(context, text)
    expand = retrieval_expand_bfs(
        ctx,
        project_id=ctx.project_id,
        seed_ids=seed_ids,
        query=query,
        context=context,
    )

    _job_checkpoint(context)
    highlight_ids = list(dict.fromkeys([*expand, *seed_ids]))
    link.highlight_nodes(ctx, node_ids=highlight_ids)
    proj = ctx.store.get_project(ctx.project_id)
    summary = get_chains().retrieval_summary.invoke(
        {
            "project_scope": proj.introduction or "",
            "payload": (
                f"User asked: {text}\n"
                f"Related node ids: {', '.join(expand[:8])}\n"
                "Brief summary; no graph writes."
            ),
        }
    )
    return {
        "reply": summary,
        "graph_write": False,
        "highlight": expand,
    }
