"""Intradoc worker — create, update, and delete intradoc ROOT + CONCEPT_I graphs."""

from __future__ import annotations

from typing import Any

from app.agents.jobs.artifact_commit import apply_intra_doc_commit
from app.agents.routing.dispatch_context import dispatch_root_id
from app.agents.workers._support import _job_checkpoint
from app.db import ToolContext
from app.errors import NotFoundError
from app.ingest.pipeline import build_intradoc_analysis
from app.llm import get_chains
from app.llm.schemas.intradoc import IntradocRevisePayload
from app.models import NodeKind
from app.tools import intradoc_commit


def _root_has_intradoc_children(ctx: ToolContext, root_id: str) -> bool:
    for nid in ctx.store.neighbors(root_id):
        try:
            n = ctx.store.get_node(nid)
        except NotFoundError:
            continue
        if n.node_kind == NodeKind.CONCEPT_I:
            return True
    return False


def intradoc_worker(ctx: ToolContext, text: str, context: dict) -> dict:
    """Run intradoc create, update, or delete from materialized supervisor intent."""
    _job_checkpoint(context)
    decision = context.get("supervisor_decision") or {}
    intent = decision.get("intent")
    if intent == "delete_intradoc":
        return _delete_intradoc(ctx, context)
    if intent == "update_intradoc":
        return _update_intradoc(ctx, text, context)
    if intent == "create_intradoc":
        return _create_intradoc(ctx, text, context)
    return {
        "reply": "Unknown intradoc action for this turn.",
        "graph_write": False,
        "error": True,
    }


def _user_revision_request(text: str, decision: dict, fields: dict) -> str:
    parts: list[str] = []
    utterance = (text or "").strip()
    if utterance:
        parts.append(utterance)
    for key in ("content", "title"):
        val = str(decision.get(key) or "").strip()
        if val:
            parts.append(val)
    hint = str(fields.get("gist") or "").strip()
    if hint and hint not in parts:
        parts.append(f"Additional context: {hint}")
    return "\n".join(parts) if parts else "Revise the concept per the user's latest message."


def _update_intradoc(ctx: ToolContext, text: str, context: dict) -> dict:
    decision = context.get("supervisor_decision") or {}
    fields = context.get("custom_fields") or {}
    concept_id = decision.get("target_id") or (context.get("selected_node_ids") or [None])[0]
    if not concept_id:
        return {
            "reply": "Select the concept or intradoc ROOT to update.",
            "graph_write": False,
            "error": True,
        }
    try:
        node = ctx.store.get_node(str(concept_id))
    except NotFoundError:
        return {"reply": "That node was not found.", "graph_write": False, "error": True}
    if node.project_id != ctx.project_id:
        return {
            "reply": "That node is not in this project.",
            "graph_write": False,
            "error": True,
        }
    if node.node_kind == NodeKind.ROOT:
        if not _root_has_intradoc_children(ctx, node.id):
            return {
                "reply": "Gist-only ROOTs are updated via gist / update_gist.",
                "graph_write": False,
                "error": True,
            }
        node_kind = "ROOT"
    elif node.node_kind == NodeKind.CONCEPT_I:
        node_kind = "CONCEPT_I"
    else:
        return {
            "reply": "Intradoc updates apply to ROOTs with concepts or CONCEPT_I nodes.",
            "graph_write": False,
            "error": True,
        }
    user_request = _user_revision_request(text, decision, fields)
    proj = ctx.store.get_project(ctx.project_id)
    _job_checkpoint(context)
    payload: IntradocRevisePayload = get_chains().intradoc_revise.invoke(
        {
            "project_scope": (proj.introduction or "")[:1000],
            "node_kind": node_kind,
            "old_title": node.title or "",
            "old_description": node.description or "",
            "user_request": user_request,
        }
    )
    node.title = payload.title
    node.description = payload.description
    ctx.store.upsert_node(node)
    return {
        "reply": "Concept updated.",
        "graph_write": True,
        "node_id": node.id,
    }


def _delete_intradoc(ctx: ToolContext, context: dict) -> dict:
    decision = context.get("supervisor_decision") or {}
    root_id = dispatch_root_id(context, store=ctx.store, project_id=ctx.project_id)
    concept_id = decision.get("target_id")
    ids: list[str] = []
    if concept_id:
        ids = [str(concept_id)]
    elif root_id:
        for nid in ctx.store.neighbors(str(root_id)):
            try:
                n = ctx.store.get_node(nid)
            except NotFoundError:
                continue
            if n.project_id == ctx.project_id and n.node_kind == NodeKind.CONCEPT_I:
                ids.append(n.id)
    if not ids:
        return {
            "reply": "Select a concept or ROOT whose intradoc concepts should be removed.",
            "graph_write": False,
            "error": True,
        }
    removed: list[str] = []
    for nid in ids:
        try:
            n = ctx.store.get_node(nid)
        except NotFoundError:
            continue
        if n.node_kind != NodeKind.CONCEPT_I:
            return {
                "reply": "Intradoc delete only applies to immutable concept nodes.",
                "graph_write": False,
                "error": True,
            }
        ctx.store.delete_node(nid, force=True)
        removed.append(nid)
    return {
        "reply": f"Removed {len(removed)} concept(s) from the intradoc graph.",
        "graph_write": True,
        "removed_node_ids": removed,
    }


def _create_intradoc(ctx: ToolContext, text: str, context: dict) -> dict:
    fields = context.get("custom_fields") or {}
    decision = context.get("supervisor_decision") or {}
    root_id = dispatch_root_id(context, store=ctx.store, project_id=ctx.project_id)
    if root_id:
        try:
            root = ctx.store.get_node(str(root_id))
        except NotFoundError:
            return {"reply": "The selected ROOT no longer exists in this project.", "error": True}
        if root.project_id != ctx.project_id or root.node_kind.value != "ROOT":
            return {
                "reply": "A deep read must be attached to a ROOT in the active project.",
                "error": True,
                "graph_write": False,
            }

    analysis_or_err = build_intradoc_analysis(
        ctx,
        decision=decision,
        fields=fields,
        utterance=text,
        worker_context=context,
        checkpoint=lambda: _job_checkpoint(context),
        root_id_hint=str(root_id) if root_id else None,
    )
    if isinstance(analysis_or_err, dict):
        return analysis_or_err
    analysis = analysis_or_err
    _job_checkpoint(context)
    bundle = intradoc_commit.build_intradoc_bundle_from_analysis(
        root_id=str(root_id) if root_id else analysis.root_id_hint,
        pending_url=analysis.pending_url,
        source_title=analysis.source_title,
        doc_description=analysis.doc_description,
        doc_type=analysis.doc_type,
        content_hash=analysis.content_hash,
        concepts=analysis.concepts,
        passages=analysis.passages,
    )
    committed = apply_intra_doc_commit(
        ctx,
        bundle=bundle,
        context_json={**context, "custom_fields": fields},
        thread_id=ctx.thread_id,
        turn_id=context.get("turn_id"),
        payload_root_id=str(root_id) if root_id else None,
    )
    out: dict[str, Any] = {
        "reply": committed.get("reply", "Intra-document graph committed."),
        "source_title": analysis.source_title,
        "doc_description": analysis.doc_description,
        "graph_write": True,
        "concept_count": len(analysis.concepts),
        "result": committed,
    }
    if analysis.pending_url:
        out["source_url"] = analysis.pending_url
    return out
