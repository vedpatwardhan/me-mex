"""Retrieval worker — graph traversal and highlights."""

from __future__ import annotations

from app.agents.workers._support import _job_checkpoint, _scorer_node
from app.config import settings
from app.db import ToolContext
from app.llm import get_chains
from app.services.decision_scorer import get_decision_scorer
from app.services.decision_trace_context import decision_trace_scope
from app.tools import link


def retrieval_worker(ctx: ToolContext, text: str, context: dict) -> dict:
    """Traverse the graph from a seed node and highlight related nodes (link + retrieval LLM).

    Expands neighbors using ``get_decision_scorer`` up to ``MAX_TRAVERSAL_DEPTH``, highlights
    via ``link.highlight_nodes``, and summarizes with ``get_chains().retrieval_summary``.

    Args:
        ctx: Tool execution context.
        text: User question guiding the traversal summary.
        context: Turn context; optional ``query_node_id`` or canvas selection seeds traversal.

    Returns:
        Reply text, ``highlight`` node ids; ``graph_write`` is always False.
    """
    _job_checkpoint(context)
    fields = context.get("custom_fields") or {}
    seed = fields.get("query_node_id") or (context.get("selected_node_ids") or [None])[0]
    if not seed:
        proj_seed = ctx.store.get_project(ctx.project_id)
        seed = proj_seed.genesis_node_id or None
    if not seed:
        return {"reply": "Graph empty.", "graph_write": False}

    proj = ctx.store.get_project(ctx.project_id)
    scorer = get_decision_scorer()
    visited = {seed}
    expand: list[str] = []
    current = seed
    max_depth = settings.MAX_TRAVERSAL_DEPTH
    top_k = max(1, settings.RETRIEVAL_TRAVERSAL_TOP_K)

    for _ in range(max_depth):
        _job_checkpoint(context)
        neighbor_ids = [n for n in ctx.store.neighbors(current) if n not in visited]
        if not neighbor_ids:
            break
        query = _scorer_node(ctx.store, current)
        front = [_scorer_node(ctx.store, nid) for nid in neighbor_ids]
        with decision_trace_scope(ctx, "retrieval_expand"):
            probs = scorer.score(query, front)
        hop = sorted(probs.items(), key=lambda x: x[1], reverse=True)[:top_k]
        for nid, _ in hop:
            if nid not in visited:
                visited.add(nid)
                expand.append(nid)
        if not hop:
            break
        current = hop[0][0]

    _job_checkpoint(context)
    link.highlight_nodes(ctx, node_ids=expand + [seed])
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
