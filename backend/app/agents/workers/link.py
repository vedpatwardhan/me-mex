"""Link worker — create, update note on, or delete graph edges."""

from __future__ import annotations

from app.agents.jobs.artifact_commit import apply_placement
from app.agents.workers._support import _job_checkpoint
from app.db import ToolContext
from app.errors import NotFoundError


def link_worker(ctx: ToolContext, context: dict) -> dict:
    """Run link create, edge-note update, or delete from materialized supervisor intent."""
    _job_checkpoint(context)
    decision = context.get("supervisor_decision") or {}
    intent = decision.get("intent")
    if intent == "delete_link":
        return _delete_link(ctx, context)
    if intent == "update_link":
        return _update_link(ctx, context)
    return _create_link(ctx, context)


# Back-compat alias for job registry and older tests.
link_place_worker = link_worker


def _delete_link(ctx: ToolContext, context: dict) -> dict:
    from app.tools import reorg as reorg_tools

    decision = context.get("supervisor_decision") or {}
    edge_id = str(decision.get("target_id") or "").strip()
    if not edge_id:
        return {
            "reply": "I need a resolved edge id to remove this connection.",
            "graph_write": False,
            "error": True,
        }
    reorg_tools.remove_edge(ctx, edge_id=edge_id)
    turn_id = context.get("turn_id")
    if turn_id:
        from app.agents.turn.journal import append_turn_effect

        append_turn_effect(
            ctx.thread_id,
            turn_id=str(turn_id),
            kind="link_edges",
            forward={"edge_ids": []},
            inverse={"edge_ids": [edge_id]},
        )
    return {
        "reply": "Connection removed from the graph.",
        "graph_write": True,
        "removed_edge_id": edge_id,
    }


def _update_link(ctx: ToolContext, context: dict) -> dict:
    from app.tools import reorg as reorg_tools

    decision = context.get("supervisor_decision") or {}
    fields = context.get("custom_fields") or {}
    edge_id = str(decision.get("target_id") or "").strip()
    if not edge_id:
        return {
            "reply": "I need a resolved edge id to update the connection note.",
            "graph_write": False,
            "error": True,
        }
    note = str(decision.get("content") or fields.get("edge_note") or "")
    reorg_tools.update_edge_note(ctx, edge_id=edge_id, note=note)
    return {"reply": "Connection note updated.", "graph_write": True, "edge_id": edge_id}


def _create_link(ctx: ToolContext, context: dict) -> dict:
    from app.agents.routing.dispatch_context import dispatch_root_id

    decision = context.get("supervisor_decision") or {}
    root_id = str(decision.get("root_id") or "").strip()
    if not root_id:
        resolved = dispatch_root_id(context, store=ctx.store, project_id=ctx.project_id)
        root_id = str(resolved or "").strip()
    if not root_id:
        return {
            "reply": "I couldn't identify the source ROOT to connect.",
            "graph_write": False,
            "error": True,
        }
    try:
        root = ctx.store.get_node(root_id)
    except NotFoundError:
        return {
            "reply": "The source ROOT was not found in this project.",
            "graph_write": False,
            "error": True,
        }
    if root.project_id != ctx.project_id or root.node_kind.value != "ROOT":
        return {
            "reply": "The source for a connection must be a ROOT node.",
            "graph_write": False,
            "error": True,
        }
    target_ids = [str(x) for x in (decision.get("target_ids") or []) if x]
    if not target_ids:
        return {
            "reply": "I need destination node ids on the link plan.",
            "graph_write": False,
            "error": True,
        }
    _job_checkpoint(context)
    ranked = [(tid, 1.0) for tid in target_ids if tid != root.id]
    if not ranked:
        return {
            "reply": "I couldn't identify a valid target node to connect.",
            "graph_write": False,
            "error": True,
        }
    committed = apply_placement(
        ctx,
        payload={"root_id": root.id, "candidates": ranked[:5]},
        thread_id=ctx.thread_id,
        turn_id=context.get("turn_id"),
    )
    return {
        "reply": committed.get("reply", f"Connected {root.title} in the graph."),
        "graph_write": True,
        "edges": committed.get("edges"),
    }
