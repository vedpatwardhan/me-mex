"""Reorg worker — hub proposals, mutable node CRUD, reorg approval."""

from __future__ import annotations

from app.agents.workers._support import _job_checkpoint
from app.config import settings
from app.db import ToolContext
from app.errors import NotFoundError
from app.models import Node, NodeKind, new_id
from app.services.decision_scorer import ScorerNode, get_decision_scorer
from app.services.decision_trace_context import decision_trace_scope
from app.tools import dock, gist
from app.tools import reorg as reorg_tools

_MUTABLE_KINDS = (NodeKind.NOTE, NodeKind.TODO, NodeKind.CONCEPT_M)


def reorg_worker(ctx: ToolContext, text: str, context: dict | None = None) -> dict:
    """Dispatch by Supervisor ``intent`` on the reorg worker."""
    context = context or {}
    decision = context.get("supervisor_decision") or {}
    intent = decision.get("intent")
    fields = context.get("custom_fields") or {}

    if intent == "approve_reorg":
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

    if intent == "create_mutable":
        _job_checkpoint(context)
        title = str(decision.get("title") or "New node")
        body = str(decision.get("content") or "")
        kind = str(decision.get("node_kind") or fields.get("node_kind") or "CONCEPT_M").upper()
        if kind in ("NOTE",):
            out = gist.create_note(ctx, title=title, body=body)
        elif kind in ("TODO",):
            out = gist.create_todo(ctx, title=title, body=body)
        else:
            nid = new_id("hub")
            node = Node(
                _id=nid,
                title=title,
                description=body,
                node_kind=NodeKind.CONCEPT_M,
                project_id=ctx.project_id,
            )
            ctx.store.upsert_node(node)
            out = {"node_id": nid}
        return {"reply": "Mutable node created.", "result": out, "graph_write": True}

    if intent == "update_mutable":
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
        ctx.store.assert_mutable(str(node_id))
        if decision.get("title"):
            node.title = str(decision["title"])
        if decision.get("content") is not None:
            node.description = str(decision["content"])
        ctx.store.upsert_node(node)
        return {"reply": "Mutable node updated.", "graph_write": True, "node_id": node.id}

    if intent == "delete_mutable":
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

    return _propose_reorg(ctx, context)


def reorg_recommend_worker(ctx: ToolContext, context: dict | None = None) -> dict:
    """Background entry: legacy name → ``reorg_worker`` with propose-only default."""
    context = context or {}
    decision = context.get("supervisor_decision") or {}
    if decision.get("intent") and decision.get("intent") != "propose_reorg":
        return reorg_worker(ctx, "", context)
    return _propose_reorg(ctx, context)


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
