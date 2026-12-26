"""Dispatch/job snapshot helpers: ROOT and selection from turn context (not custom_fields)."""

from __future__ import annotations

from typing import Any

from app.agents.routing.referenced_nodes import referenced_node_row_map
from app.errors import NotFoundError


def referenced_row_map(
    context: dict[str, Any],
    *,
    store: Any | None = None,
    project_id: str = "",
) -> dict[str, dict[str, Any]]:
    """Referenced id → row map for dispatch snapshots."""
    if store is not None and project_id:
        return referenced_node_row_map(store, project_id, context)
    explicit = context.get("referenced_nodes")
    if isinstance(explicit, list):
        return {str(row["id"]): row for row in explicit if isinstance(row, dict) and row.get("id")}
    return {}


def root_ids_from_referenced_rows(
    context: dict[str, Any],
    row_map: dict[str, dict[str, Any]],
) -> list[str]:
    """ROOT node ids implied by ``selected_node_ids`` and referenced rows."""
    roots: list[str] = []
    for node_id in context.get("selected_node_ids") or []:
        if row_map.get(str(node_id), {}).get("node_kind") == "ROOT":
            roots.append(str(node_id))
    return list(dict.fromkeys(roots))


def root_ids_from_store(
    context: dict[str, Any],
    *,
    store: Any,
    project_id: str,
) -> list[str]:
    """ROOT ids from UI selection when candidate rows are not on the snapshot."""
    roots: list[str] = []
    for node_id in context.get("selected_node_ids") or []:
        try:
            node = store.get_node(str(node_id))
        except NotFoundError:
            continue
        if node.project_id == project_id and node.node_kind.value == "ROOT":
            roots.append(node.id)
    return list(dict.fromkeys(roots))


def dispatch_root_id(
    context: dict[str, Any],
    *,
    store: Any | None = None,
    project_id: str = "",
) -> str | None:
    """Resolve the paper ROOT for workers from turn/dispatch context.

    Priority: supervisor decision → pinned_root_id → single selected ROOT.
    Does not read ``custom_fields.root_id``.
    """
    decision = context.get("supervisor_decision") or {}
    if isinstance(decision, dict):
        rid = decision.get("root_id")
        if rid:
            return str(rid)
    if context.get("pinned_root_id"):
        return str(context["pinned_root_id"])
    row_map = referenced_row_map(context, store=store, project_id=project_id)
    roots = root_ids_from_referenced_rows(context, row_map)
    if len(roots) == 1:
        return roots[0]
    if store and project_id:
        store_roots = root_ids_from_store(context, store=store, project_id=project_id)
        if len(store_roots) == 1:
            return store_roots[0]
    return None


def root_id_from_worker_output(output: dict[str, Any]) -> str | None:
    """Extract committed ROOT id from gist/intradoc/link worker output shapes."""
    result = output.get("result")
    if isinstance(result, dict):
        if result.get("root_id"):
            return str(result["root_id"])
        nested = result.get("result")
        if isinstance(nested, dict) and nested.get("root_id"):
            return str(nested["root_id"])
    if output.get("root_id"):
        return str(output["root_id"])
    return None


def apply_dispatch_root(context: dict[str, Any], root_id: str) -> dict[str, Any]:
    """Copy context and record ``root_id`` on decision, selection, and resolved_refs."""
    rid = str(root_id)
    out = dict(context)
    decision = dict(out.get("supervisor_decision") or {})
    decision["root_id"] = rid
    out["supervisor_decision"] = decision

    existing = [str(x) for x in (out.get("selected_node_ids") or []) if x]
    if rid not in existing:
        out["selected_node_ids"] = [*existing, rid]

    resolved = dict(out.get("resolved_refs") or {})
    node_ids = [str(x) for x in (resolved.get("node_ids") or []) if x]
    if rid not in node_ids:
        node_ids.append(rid)
    resolved["node_ids"] = node_ids
    out["resolved_refs"] = resolved

    out["pinned_root_id"] = rid
    return out
