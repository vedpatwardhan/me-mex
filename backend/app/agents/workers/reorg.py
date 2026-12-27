"""Reorg worker — mutable node CRUD, hub-split preview, and reorg approval."""

from __future__ import annotations

from app.agents.turn.context import dispatch_user_text
from app.agents.workers._support import _job_checkpoint
from app.db import ToolContext
from app.graph.mutable_parent import is_genesis_node
from app.graph.reorg_rewire import hub_neighbor_ids
from app.models import NodeKind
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


reorg_recommend_worker = reorg_worker


def _approve_reorg(ctx: ToolContext, context: dict) -> dict:
    from app.agents.hitl.approval_resume import finalize_reorg_commit_result
    from app.agents.reorg.commit import commit_reorg_split

    decision = context.get("supervisor_decision") or {}
    fields = context.get("custom_fields") or {}
    approval_id = decision.get("target_id") or fields.get("approval_id")
    if not approval_id:
        return {
            "reply": "Select the reorg preview to confirm, or pass approval_id.",
            "graph_write": False,
            "error": True,
        }
    guidance = dispatch_user_text(context)
    result = commit_reorg_split(
        ctx,
        approval_id=str(approval_id),
        user_guidance=guidance,
        resolve_approval=True,
    )
    if result.get("error"):
        return result
    return finalize_reorg_commit_result(
        store=ctx.store,
        project_id=ctx.project_id,
        thread_id=ctx.thread_id,
        approval_id=str(approval_id),
        result=result,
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
    node = ctx.store.find_node(str(node_id))
    if node is None:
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
    node = ctx.store.find_node(str(node_id))
    if node is None:
        return {"reply": "That node was not found.", "graph_write": False, "error": True}
    if node.node_kind not in _MUTABLE_KINDS:
        return {
            "reply": "Only mutable nodes can be deleted via reorg.",
            "graph_write": False,
            "error": True,
        }
    reorg_tools.delete_node(ctx, node_id=str(node_id))
    return {"reply": "Mutable node removed.", "graph_write": True}


def _propose_reorg_hub_id(context: dict) -> str | None:
    decision = context.get("supervisor_decision") or {}
    hub_id = str(decision.get("target_id") or "").strip()
    return hub_id or None


def _propose_reorg(ctx: ToolContext, context: dict) -> dict:
    _job_checkpoint(context)
    hub_id = _propose_reorg_hub_id(context)
    if not hub_id:
        return {
            "reply": "Reorg preview needs a hub id from reorg_hub_candidates on the plan row.",
            "graph_write": False,
            "error": True,
        }
    hub = ctx.store.find_node(hub_id)
    if hub is None:
        return {"reply": "That hub was not found.", "graph_write": False, "error": True}
    if hub.project_id != ctx.project_id:
        return {"reply": "That hub is not in this project.", "graph_write": False, "error": True}

    neighbor_ids = sorted(hub_neighbor_ids(ctx.store, ctx.project_id, hub.id))
    degree = ctx.store.degree(hub.id)
    strategy = "wrapper" if is_genesis_node(hub) else "replacement"
    neighbor_preview = []
    for nid in neighbor_ids[:12]:
        n = ctx.store.find_node(nid)
        if n is not None:
            neighbor_preview.append({"id": n.id, "title": n.title})

    prop = reorg_tools.write_reorg_proposal(
        ctx,
        proposal={
            "before": {
                "hub_id": hub.id,
                "hub_title": hub.title,
                "degree": degree,
                "strategy": strategy,
                "neighbor_ids": neighbor_ids,
            },
            "after": {"split": True},
        },
    )
    preview = {
        "proposal_id": prop["proposal_id"],
        "hub_id": hub.id,
        "hub_title": hub.title,
        "degree": degree,
        "strategy": strategy,
        "neighbor_preview": neighbor_preview,
        "before": {"hub_id": hub.id},
    }
    _job_checkpoint(context)
    approval_id = dock.enqueue_pending_approval(
        ctx,
        approval_type="reorg",
        title=f"Split crowded hub “{hub.title}”?",
        payload=preview,
    )
    return {
        "reply": (
            "Crowded hub is ready for your split guidance — confirm with approve_reorg "
            "and say how to group its neighbors."
        ),
        "approval_id": approval_id,
        "approval_type": "reorg",
        "graph_write": False,
    }
