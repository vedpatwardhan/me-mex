"""Reorg worker — mutable node CRUD, hub-split preview, and reorg approval."""

from __future__ import annotations

from app.agents.workers._support import _job_checkpoint
from app.config import settings
from app.db import ToolContext
from app.errors import NotFoundError
from app.models import NodeKind
from app.services.decision_scorer import ScorerNode, get_decision_scorer
from app.services.decision_trace_context import decision_trace_scope
from app.tools import dock
from app.tools import reorg as reorg_tools

_MUTABLE_KINDS = (NodeKind.NOTE, NodeKind.TODO, NodeKind.CONCEPT_M)


def reorg_worker(ctx: ToolContext, context: dict) -> dict:
    """Run reorg actions from materialized supervisor intent."""
    _job_checkpoint(context)
    decision = context.get("supervisor_decision") or {}
    intent = decision.get("intent")
    if intent == "approve_reorg":
        return _approve_reorg(ctx, context)
    if intent == "create_mutable":
        return _create_mutable(ctx, context)
    if intent == "update_mutable":
        return _update_mutable(ctx, context)
    if intent == "delete_mutable":
        return _delete_mutable(ctx, context)
    return _propose_reorg(ctx, context)


# Job registry entry (same handler as foreground/sync paths).
reorg_recommend_worker = reorg_worker


def _approve_reorg(ctx: ToolContext, context: dict) -> dict:
    decision = context.get("supervisor_decision") or {}
    fields = context.get("custom_fields") or {}
    approval_id = decision.get("target_id") or fields.get("approval_id")
    if not approval_id:
        return {
            "reply": "Select the reorg preview to confirm, or pass approval_id.",
            "graph_write": False,
            "error": True,
        }
    from app.agents.hitl.approval_resume import resume_approval

    return resume_approval(
        store=ctx.store,
        project_id=ctx.project_id,
        thread_id=ctx.thread_id,
        approval_id=str(approval_id),
        action="approve",
        context_json=context,
    )


def _mutable_kind_from_context(context: dict) -> NodeKind:
    decision = context.get("supervisor_decision") or {}
    fields = context.get("custom_fields") or {}
    raw = str(decision.get("node_kind") or fields.get("node_kind") or "CONCEPT_M").upper()
    if raw in ("HUB",):
        return NodeKind.CONCEPT_M
    return NodeKind(raw)


def _create_mutable(ctx: ToolContext, context: dict) -> dict:
    decision = context.get("supervisor_decision") or {}
    title = str(decision.get("title") or "New node")
    body = str(decision.get("content") or "")
    kind = _mutable_kind_from_context(context)
    out = reorg_tools.create_mutable_node(
        ctx,
        node_kind=kind,
        title=title,
        body=body,
    )
    return {"reply": "Mutable node created.", "result": out, "graph_write": True}


def _update_mutable(ctx: ToolContext, context: dict) -> dict:
    decision = context.get("supervisor_decision") or {}
    fields = context.get("custom_fields") or {}
    node_id = decision.get("target_id") or fields.get("node_id")
    if not node_id:
        return {"reply": "Select the mutable node to update.", "graph_write": False}
    try:
        node = ctx.store.get_node(str(node_id))
    except NotFoundError:
        return {"reply": "That node was not found.", "graph_write": False, "error": True}
    if node.node_kind not in _MUTABLE_KINDS:
        return {
            "reply": "Only mutable nodes (hubs, notes, todos) can be updated here.",
            "graph_write": False,
            "error": True,
        }
    reorg_tools.edit_mutable_node(
        ctx,
        node_id=str(node_id),
        title=str(decision["title"]) if decision.get("title") else None,
        description=str(decision["content"]) if decision.get("content") is not None else None,
    )
    return {"reply": "Mutable node updated.", "graph_write": True, "node_id": str(node_id)}


def _delete_mutable(ctx: ToolContext, context: dict) -> dict:
    decision = context.get("supervisor_decision") or {}
    fields = context.get("custom_fields") or {}
    node_id = decision.get("target_id") or fields.get("node_id")
    if not node_id:
        return {"reply": "Select the mutable node to remove.", "graph_write": False}
    try:
        node = ctx.store.get_node(str(node_id))
    except NotFoundError:
        return {"reply": "That node was not found.", "graph_write": False, "error": True}
    if node.node_kind not in _MUTABLE_KINDS:
        return {
            "reply": "Only mutable nodes can be deleted via reorg.",
            "graph_write": False,
            "error": True,
        }
    reorg_tools.delete_node(ctx, node_id=str(node_id))
    return {"reply": "Mutable node removed.", "graph_write": True}


def _propose_reorg(ctx: ToolContext, context: dict) -> dict:
    _job_checkpoint(context)
    nodes = ctx.store.list_nodes(ctx.project_id)
    crowded = [n for n in nodes if ctx.store.degree(n.id) > settings.DEGREE_THRESHOLD]
    if not crowded:
        return {"reply": "No crowded hubs.", "graph_write": False}
    hub = crowded[0]
    neighbor_ids = ctx.store.neighbors(hub.id)[:12]
    if not neighbor_ids:
        return {"reply": "Hub has no neighbors to score.", "graph_write": False}
    by_id = {n.id: n for n in nodes}
    query = ScorerNode(
        id=hub.id,
        title=hub.title,
        node_kind=hub.node_kind.value,
        description=hub.description or "",
    )
    front = [
        ScorerNode(
            id=nid,
            title=by_id[nid].title,
            node_kind=by_id[nid].node_kind.value,
            description=by_id[nid].description or "",
        )
        for nid in neighbor_ids
        if nid in by_id
    ]
    with decision_trace_scope(ctx, "reorg_neighbor"):
        probs = get_decision_scorer().score(query, front)
    _job_checkpoint(context)
    ranked = sorted(probs.items(), key=lambda x: x[1], reverse=True)[:5]
    prop = reorg_tools.write_reorg_proposal(
        ctx,
        proposal={
            "before": {"hub_id": hub.id},
            "after": {"split": True},
            "moves": [{"node_id": nid, "parent_id": hub.id, "score": s} for nid, s in ranked],
            "scores": ranked,
        },
    )
    preview = reorg_tools.preview_reorg_diff(ctx, proposal_id=prop["proposal_id"])
    _job_checkpoint(context)
    approval_id = dock.enqueue_pending_approval(
        ctx,
        approval_type="reorg",
        title=f"Reorganize {hub.title}?",
        payload=preview,
    )
    return {
        "reply": "Reorg preview is ready—confirm with approve_reorg when you want to apply it.",
        "approval_id": approval_id,
        "approval_type": "reorg",
        "graph_write": False,
    }
