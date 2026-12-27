"""Deterministic gist-only ROOT mutations."""

from __future__ import annotations

from app.db import ToolContext
from app.models import Node, NodeKind, new_id
from app.services.timing import timed_tool


@timed_tool
def create_or_update_root_gist(
    ctx: ToolContext,
    *,
    title: str,
    gist: str,
    root_id: str | None = None,
) -> dict:
    """Upsert an immutable ROOT with title and gist text."""
    store = ctx.store
    rid = root_id or new_id("root")
    node = Node(
        _id=rid,
        title=title,
        description=gist,
        node_kind=NodeKind.ROOT,
        project_id=ctx.project_id,
    )
    store.upsert_node(node)
    return {"root_id": rid, "title": title, "gist": gist}


def attach_source_uri(ctx: ToolContext, *, root_id: str, uri: str) -> dict:
    """Set ``source_uri`` on an existing ROOT node."""
    node = ctx.store.get_node(root_id)
    if node.node_kind != NodeKind.ROOT:
        raise ValueError("attach_source_uri requires ROOT")
    node.source_uri = uri
    node.metadata["source_uri"] = uri
    ctx.store.upsert_node(node)
    return {"root_id": root_id, "source_uri": uri}
