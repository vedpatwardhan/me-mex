"""Apply worker artifacts directly to Mongo (auto-commit path). Reorg stays on approval resume."""

from __future__ import annotations

from typing import Any

from app.db import ToolContext
from app.db.store import Store
from app.models import IntradocBundle
from app.tools import gist, intradoc_commit, link, project


def apply_gist_root(
    ctx: ToolContext,
    *,
    payload: dict[str, Any],
    thread_id: str,
    turn_id: str | None = None,
) -> dict[str, Any]:
    root_id = payload.get("root_id")
    created = gist.create_or_update_root_gist(
        ctx,
        title=str(payload.get("title") or "Untitled"),
        gist=str(payload.get("gist") or ""),
        root_id=str(root_id) if root_id else None,
    )
    source_uri = payload.get("source_uri")
    if created.get("root_id") and source_uri:
        gist.attach_source_uri(ctx, root_id=created["root_id"], uri=str(source_uri))
    if turn_id and created.get("root_id"):
        from app.agents.turn.journal import append_turn_effect

        append_turn_effect(
            thread_id,
            turn_id=str(turn_id),
            kind="gist",
            forward={"root_id": created["root_id"], "gist": payload.get("gist")},
            inverse={"root_id": created["root_id"]},
        )
    return {
        "status": "committed",
        "graph_write": True,
        "result": created,
        "reply": "ROOT gist saved to the graph.",
    }


def apply_placement(
    ctx: ToolContext,
    *,
    payload: dict[str, Any],
    thread_id: str,
    turn_id: str | None = None,
) -> dict[str, Any]:
    root_id = str(payload["root_id"])
    candidates = payload.get("candidates") or []
    if candidates and isinstance(candidates[0], (list, tuple)):
        targets = [str(c[0]) for c in candidates[:2]]
    elif candidates:
        targets = [str(c) for c in candidates[:2]]
    else:
        targets = [str(x) for x in (payload.get("target_ids") or [])[:2]]
    edge_result = link.create_root_insight_edges(ctx, root_id=root_id, target_ids=targets)
    if turn_id:
        from app.agents.turn.journal import append_turn_effect

        eids = edge_result.get("edge_ids") or []
        append_turn_effect(
            thread_id,
            turn_id=str(turn_id),
            kind="link_edges",
            forward={"root_id": root_id, "edge_ids": eids},
            inverse={"edge_ids": eids},
        )
    from app.agents.session.session_plane import record_recent_graph_change

    record_recent_graph_change(
        store=ctx.store,
        project_id=ctx.project_id,
        thread_id=thread_id,
        operation="link",
        payload=payload,
        result={"edges": targets, **edge_result},
    )
    return {
        "status": "committed",
        "graph_write": True,
        "edges": targets,
        "reply": "Connections added to the graph.",
    }


def _resolve_intradoc_commit_root_id(
    ctx: ToolContext,
    bundle: IntradocBundle,
    *,
    context_json: dict[str, Any] | None,
    payload_root_id: str | None,
) -> str:
    from app.agents.routing.dispatch_context import dispatch_root_id

    store = ctx.store
    project_id = ctx.project_id
    root_id = (
        dispatch_root_id(context_json or {}, store=store, project_id=project_id)
        or payload_root_id
        or bundle.root_id
    )
    if root_id:
        root = store.get_node(str(root_id))
        if root.project_id != project_id or root.node_kind.value != "ROOT":
            raise ValueError("Intra-doc commit requires a ROOT in the active project")
        return str(root_id)
    if bundle.pending_url:
        existing_root = next(
            (
                node
                for node in store.list_nodes(project_id)
                if node.node_kind.value == "ROOT" and node.source_uri == bundle.pending_url
            ),
            None,
        )
        if existing_root:
            return existing_root.id
        created = gist.create_or_update_root_gist(
            ctx,
            title=bundle.source_title or "Untitled source",
            gist=bundle.doc_description,
        )
        rid = created["root_id"]
        gist.attach_source_uri(ctx, root_id=rid, uri=bundle.pending_url)
        return str(rid)
    created = gist.create_or_update_root_gist(
        ctx,
        title=bundle.source_title or "Untitled source",
        gist=bundle.doc_description,
    )
    return str(created["root_id"])


def apply_intra_doc_commit(
    ctx: ToolContext,
    *,
    bundle: IntradocBundle,
    context_json: dict[str, Any] | None,
    thread_id: str,
    turn_id: str | None = None,
    payload_root_id: str | None = None,
) -> dict[str, Any]:
    """Commit an in-memory intradoc bundle to the graph (dock create path)."""
    root_id = _resolve_intradoc_commit_root_id(
        ctx, bundle, context_json=context_json, payload_root_id=payload_root_id
    )
    result = intradoc_commit.commit_intradoc_bundle(ctx, bundle=bundle, root_id=str(root_id))
    from app.agents.session.session_plane import record_recent_graph_change

    record_recent_graph_change(
        store=ctx.store,
        project_id=ctx.project_id,
        thread_id=thread_id,
        operation="intradoc",
        payload={"root_id": root_id, "concept_count": len(bundle.concepts)},
        result=result,
    )
    return {
        **result,
        "status": "committed",
        "graph_write": True,
        "reply": "Intra-document graph committed.",
    }


def apply_project_scope(
    *,
    store: Store,
    project_id: str,
    thread_id: str,
    introduction: str,
    turn_id: str | None = None,
) -> dict[str, Any]:
    ctx = ToolContext(project_id=project_id, thread_id=thread_id, store=store)
    prev_intro = (store.get_project(project_id).introduction or "") if store else ""
    project.update_project_scope(ctx, introduction=str(introduction))
    if turn_id:
        from app.agents.turn.journal import append_turn_effect

        append_turn_effect(
            thread_id,
            turn_id=str(turn_id),
            kind="project_scope",
            forward={"introduction": str(introduction)},
            inverse={"previous_introduction": prev_intro},
        )
    return {
        "status": "committed",
        "scope_committed": True,
        "graph_write": True,
        "reply": "Project scope updated.",
    }
