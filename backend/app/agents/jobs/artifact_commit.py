"""Apply worker artifacts directly to Mongo (auto-commit path). Reorg stays on approval resume."""

from __future__ import annotations

from typing import Any

from app.db import ToolContext
from app.db.store import Store
from app.tools import gist, link, project, staging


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
            kind="gist_root",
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
            kind="placement_edges",
            forward={"root_id": root_id, "edge_ids": eids},
            inverse={"edge_ids": eids},
        )
    from app.agents.session.session_plane import record_recent_graph_change

    record_recent_graph_change(
        store=ctx.store,
        project_id=ctx.project_id,
        thread_id=thread_id,
        operation="placement",
        payload=payload,
        result={"edges": targets, **edge_result},
    )
    return {
        "status": "committed",
        "graph_write": True,
        "edges": targets,
        "reply": "Connections added to the graph.",
    }


def apply_intra_doc_staging(
    ctx: ToolContext,
    *,
    payload: dict[str, Any],
    context_json: dict[str, Any] | None,
    thread_id: str,
    turn_id: str | None = None,
) -> dict[str, Any]:
    store = ctx.store
    project_id = ctx.project_id
    staging_key = payload.get("staging_key")
    if not staging_key:
        raise ValueError("staging_key required")
    from app.agents.routing.dispatch_context import dispatch_root_id

    bundle = store.get_staging(staging_key)
    root_id = (
        dispatch_root_id(context_json or {}, store=store, project_id=project_id)
        or payload.get("root_id")
        or bundle.root_id
    )
    if root_id:
        root = store.get_node(str(root_id))
        if root.project_id != project_id or root.node_kind.value != "ROOT":
            raise ValueError("Intra-doc commit requires a ROOT in the active project")
    elif bundle.pending_url:
        existing_root = next(
            (
                node
                for node in store.list_nodes(project_id)
                if node.node_kind.value == "ROOT" and node.source_uri == bundle.pending_url
            ),
            None,
        )
        if existing_root:
            root_id = existing_root.id
        else:
            created = gist.create_or_update_root_gist(
                ctx,
                title=bundle.source_title or "Untitled source",
                gist=bundle.doc_description,
            )
            root_id = created["root_id"]
            gist.attach_source_uri(ctx, root_id=root_id, uri=bundle.pending_url)
    else:
        created = gist.create_or_update_root_gist(
            ctx,
            title=bundle.source_title or "Untitled source",
            gist=bundle.doc_description,
        )
        root_id = created["root_id"]
    bundle.root_id = str(root_id)
    store.upsert_staging(staging_key, bundle)
    result = staging.commit_intra_doc_graph(ctx, staging_key=str(staging_key), root_id=str(root_id))
    from app.agents.session.session_plane import record_recent_graph_change

    record_recent_graph_change(
        store=store,
        project_id=project_id,
        thread_id=thread_id,
        operation="intra_doc_staging",
        payload=payload,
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
