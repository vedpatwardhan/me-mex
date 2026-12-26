"""Link worker — placements and edge edits."""

from __future__ import annotations

from app.agents.workers._support import _job_checkpoint, _scorer_node
from app.db import ToolContext
from app.errors import NotFoundError
from app.services.decision_scorer import ScorerNode, get_decision_scorer
from app.services.decision_trace_context import decision_trace_scope


def link_place_worker(ctx: ToolContext, context: dict) -> dict:
    """Create, update, or remove graph edges between ROOT and targets (link + reorg tools).

    Intents: ``link`` (explicit ``target_ids`` or decision-scorer frontier ranking),
    ``delete_link``, ``update_link``. Commits placements via ``artifact_commit.apply_placement``;
    edge mutations use ``reorg.remove_edge`` / ``update_edge_note``.

    Args:
        ctx: Tool execution context.
        context: Turn context with ``supervisor_decision``, ``custom_fields``, and optional
            ``resolved_refs`` / referenced nodes.

    Returns:
        Worker output with edges list on successful link placement.
    """
    _job_checkpoint(context)
    fields = context.get("custom_fields") or {}
    decision = context.get("supervisor_decision") or {}
    intent = decision.get("intent")
    if intent in ("delete_link", "update_link"):
        from app.tools import reorg as reorg_tools

        edge_id = decision.get("target_id") or fields.get("edge_id")
        if not edge_id and intent == "delete_link":
            from app.agents.routing.dispatch_context import dispatch_root_id

            root_id = dispatch_root_id(context, store=ctx.store, project_id=ctx.project_id)
            target_ids = decision.get("target_ids") or []
            if not target_ids and decision.get("target_id"):
                target_ids = [decision["target_id"]]
            if root_id and target_ids:
                for edge in ctx.store.list_edges(ctx.project_id):
                    pair = {edge.source_id, edge.target_id}
                    if root_id in pair and str(target_ids[0]) in pair:
                        edge_id = edge.id
                        break
        if not edge_id:
            return {
                "reply": "I need an edge id or a ROOT + target pair to update or remove a link.",
                "graph_write": False,
                "error": True,
            }
        if intent == "delete_link":
            reorg_tools.remove_edge(ctx, edge_id=str(edge_id))
            turn_id = context.get("turn_id")
            if turn_id:
                from app.agents.turn.journal import append_turn_effect

                append_turn_effect(
                    ctx.thread_id,
                    turn_id=str(turn_id),
                    kind="placement_edges",
                    forward={"edge_ids": []},
                    inverse={"edge_ids": [str(edge_id)]},
                )
            return {
                "reply": "Connection removed from the graph.",
                "graph_write": True,
                "removed_edge_id": str(edge_id),
            }
        note = decision.get("content") or fields.get("edge_note") or ""
        reorg_tools.update_edge_note(ctx, edge_id=str(edge_id), note=str(note))
        return {"reply": "Connection note updated.", "graph_write": True, "edge_id": str(edge_id)}
    from app.agents.routing.dispatch_context import dispatch_root_id

    root_id = dispatch_root_id(context, store=ctx.store, project_id=ctx.project_id)
    if not root_id:
        return {
            "reply": "I couldn't identify the source ROOT to connect. Select it or clarify its title.",
            "graph_write": False,
            "error": True,
        }
    try:
        root = ctx.store.get_node(str(root_id))
    except NotFoundError:
        return {
            "reply": "I couldn't find the source ROOT in this project. Please select it or clarify the paper title.",
            "graph_write": False,
            "error": True,
        }
    if root.project_id != ctx.project_id or root.node_kind.value != "ROOT":
        return {
            "reply": "The source for a connection must be a ROOT node.",
            "graph_write": False,
            "error": True,
        }
    nodes = ctx.store.list_nodes(ctx.project_id)
    selected_targets = decision.get("target_ids") or []
    if not selected_targets and decision.get("target_id"):
        selected_targets = [decision["target_id"]]
    if not selected_targets:
        selected_targets = fields.get("target_ids") or []
        if isinstance(selected_targets, str):
            selected_targets = [selected_targets]

    if selected_targets:
        targets = []
        for target_id in selected_targets:
            try:
                target = ctx.store.get_node(str(target_id))
            except NotFoundError:
                return {
                    "reply": "I couldn't find one of the requested target nodes in this project.",
                    "graph_write": False,
                    "error": True,
                }
            if target.project_id != ctx.project_id or target.node_kind.value == "CONCEPT_I":
                return {
                    "reply": "I couldn't validate one of the requested connection targets.",
                    "graph_write": False,
                    "error": True,
                }
            if target.id != root.id:
                targets.append((target.id, 1.0))
        ranked = targets
    else:
        frontier = [node for node in nodes if node.id != root_id][:10]
        query = _scorer_node(ctx.store, str(root_id))
        front = [
            ScorerNode(
                id=node.id,
                title=node.title,
                node_kind=node.node_kind.value,
                description=node.description or "",
            )
            for node in frontier
        ]
        with decision_trace_scope(ctx, "placement"):
            probs = get_decision_scorer().score(query, front)
        _job_checkpoint(context)
        ranked = sorted(probs.items(), key=lambda x: x[1], reverse=True)[:5]
    if not ranked:
        return {
            "reply": "I couldn't identify a valid target node to connect.",
            "graph_write": False,
            "error": True,
        }

    _job_checkpoint(context)
    from app.agents.jobs.artifact_commit import apply_placement

    placement_payload = {
        "root_id": root.id,
        "candidates": ranked[:5],
    }
    committed = apply_placement(
        ctx,
        payload=placement_payload,
        thread_id=ctx.thread_id,
        turn_id=context.get("turn_id"),
    )
    return {
        "reply": committed.get("reply", f"Connected {root.title} in the graph."),
        "graph_write": True,
        "edges": committed.get("edges"),
    }
