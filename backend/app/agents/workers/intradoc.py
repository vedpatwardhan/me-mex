"""Intradoc worker — deep read and concept graph staging."""

from __future__ import annotations

from app.agents.routing.source_reference import resolve_source_reference
from app.agents.workers._support import (
    _content_hash_for_text,
    _document_title,
    _job_checkpoint,
    _resolve_structure_for_text,
)
from app.db import ToolContext
from app.errors import NotFoundError
from app.ingest.document_structure import text_from_sections
from app.llm import get_chains
from app.models import NodeKind
from app.tools import fetch as fetch_tool
from app.tools import staging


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
    """Deep-read a source: structure, ``get_chains().intradoc``, stage and commit intra-doc graph.

    Fetches or uses ``raw_text``, resolves ROOT attachment, runs document structure for
    intradoc-flagged sections, invokes the intradoc chain for concepts/passages, upserts via
    ``staging.upsert_staging_bundle``, and commits with ``artifact_commit.apply_intra_doc_staging``.
    Honors cooperative ``_job_checkpoint`` for background jobs.

    Args:
        ctx: Tool execution context.
        text: User utterance (passed as ``user_intent`` to the intradoc chain).
        context: Turn context with supervisor decision and optional ``root_id`` / selection.

    Returns:
        Worker output including staging_key, doc_description, and graph_write flag.
    """
    _job_checkpoint(context)
    fields = context.get("custom_fields") or {}
    decision = context.get("supervisor_decision") or {}
    from app.agents.routing.dispatch_context import dispatch_root_id

    root_id = dispatch_root_id(context, store=ctx.store, project_id=ctx.project_id)
    intent = decision.get("intent")

    if intent == "update_intradoc":
        concept_id = decision.get("target_id") or (context.get("selected_node_ids") or [None])[0]
        if not concept_id:
            return {
                "reply": "Select the concept under the paper ROOT to update.",
                "graph_write": False,
                "error": True,
            }
        try:
            node = ctx.store.get_node(str(concept_id))
        except NotFoundError:
            return {"reply": "That concept was not found.", "graph_write": False, "error": True}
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
        elif node.node_kind != NodeKind.CONCEPT_I:
            return {
                "reply": "Intradoc updates apply to ROOTs with concepts or CONCEPT_I nodes.",
                "graph_write": False,
                "error": True,
            }
        if decision.get("title"):
            node.title = str(decision["title"])
        if decision.get("content") is not None:
            node.description = str(decision["content"])
        ctx.store.upsert_node(node)
        return {
            "reply": "Concept updated.",
            "graph_write": True,
            "node_id": node.id,
        }

    if intent == "delete_intradoc":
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

    if intent != "create_intradoc":
        return {
            "reply": "Unknown intradoc action for this turn.",
            "graph_write": False,
            "error": True,
        }

    source = resolve_source_reference(
        text,
        fields,
        selected_reference=decision.get("source_reference"),
        selected_field=decision.get("source_field"),
    )
    if decision.get("source_error"):
        return {
            "reply": decision["source_error"],
            "source_error": decision["source_error"],
            "graph_write": False,
            "error": True,
        }
    if source.error:
        return {
            "reply": source.error,
            "source_error": source.error,
            "graph_write": False,
            "error": True,
        }
    url = source.url
    title = fields.get("title") or "Document"
    doc_text = str(fields.get("raw_text") or "").strip()
    content_hash = ""
    if url:
        _job_checkpoint(context)
        fetched = fetch_tool.fetch_normalized_text(ctx, url)
        doc_text = fetched.get("text") or ""
        content_hash = fetched["content_hash"]
        if not doc_text.strip():
            return {
                "reply": (
                    "I couldn't extract readable text from that source, so I haven't staged an "
                    "analysis. Please check the link or send the document text."
                ),
                "source_url": url,
                "source_error": fetched.get("error") or "empty_document",
                "graph_write": False,
                "error": True,
            }
        title = fields.get("title") or _document_title(doc_text) or title
    if doc_text.strip() and not content_hash:
        content_hash = _content_hash_for_text(doc_text)
    if not doc_text.strip():
        return {
            "reply": "Share a document link or excerpt and I'll analyze that source.",
            "graph_write": False,
            "error": True,
        }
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

    _job_checkpoint(context)
    structure, _structure_ms = _resolve_structure_for_text(
        doc_text,
        content_hash or _content_hash_for_text(doc_text),
        purpose="intradoc",
        worker_context=context,
        utterance=text,
        project_id=ctx.project_id,
        thread_id=ctx.thread_id,
        checkpoint=lambda: _job_checkpoint(context),
    )
    intradoc_body = text_from_sections(doc_text, structure.sections, flag="include_for_intradoc")
    analyze_text = intradoc_body.strip() or doc_text
    analysis = get_chains().intradoc.invoke(
        {
            "text": analyze_text,
            "doc_title": title,
            "user_intent": text,
            "structure_sections": [s.model_dump() for s in structure.sections],
            "gist_text": fields.get("gist") or "",
            "checkpoint": lambda: _job_checkpoint(context),
        }
    )
    _job_checkpoint(context)
    concepts = analysis.get("concepts") or []
    if not concepts:
        return {
            "reply": "I couldn't extract grounded concepts from that document, so nothing was staged.",
            "source_url": url,
            "error": True,
            "graph_write": False,
        }
    key_out = staging.upsert_staging_bundle(
        ctx,
        root_id=str(root_id) if root_id else None,
        pending_url=url,
        concepts=concepts,
        passages=analysis.get("passages") or [],
        source_title=title,
        doc_description=str(analysis.get("doc_description") or ""),
        doc_type=str(analysis.get("doc_type") or "paper"),
        content_hash=content_hash,
    )
    _job_checkpoint(context)
    from app.agents.jobs.artifact_commit import apply_intra_doc_staging

    ctx_json = {**context, "custom_fields": fields}
    committed = apply_intra_doc_staging(
        ctx,
        payload={**key_out, "root_id": root_id},
        context_json=ctx_json,
        thread_id=ctx.thread_id,
        turn_id=context.get("turn_id"),
    )
    return {
        "reply": committed.get("reply", "Intra-document graph committed."),
        "source_url": url,
        "source_title": title,
        "doc_description": analysis.get("doc_description") or "",
        "graph_write": True,
        "staging_key": key_out.get("staging_key"),
        "result": committed,
    }
