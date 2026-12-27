"""Gist worker — create, update, and delete gist-only ROOT papers."""

from __future__ import annotations

from typing import Any

from app.agents.jobs.artifact_commit import apply_gist_root
from app.agents.routing.dispatch_context import dispatch_root_id
from app.agents.workers._support import _job_checkpoint
from app.db import ToolContext
from app.errors import NotFoundError
from app.ingest.gist_pipeline import build_ingest_draft
from app.llm import get_chains
from app.llm.schemas.gist import GistRootPayload
from app.models import NodeKind


def _root_is_gist_only(ctx: ToolContext, root_id: str) -> bool:
    for nid in ctx.store.neighbors(root_id):
        try:
            n = ctx.store.get_node(nid)
        except NotFoundError:
            continue
        if n.node_kind == NodeKind.CONCEPT_I:
            return False
    return True


def gist_worker(ctx: ToolContext, text: str, context: dict) -> dict:
    """Run gist-only ROOT create, update, or delete from materialized supervisor intent."""
    _job_checkpoint(context)
    decision = context.get("supervisor_decision") or {}
    intent = decision.get("intent")
    if intent == "delete_gist":
        return _delete_gist_root(ctx, context)
    if intent == "update_gist":
        return _update_gist(ctx, text, context)
    return _create_gist(ctx, text, context)


def _delete_gist_root(ctx: ToolContext, context: dict) -> dict:
    root_id = dispatch_root_id(context, store=ctx.store, project_id=ctx.project_id)
    if not root_id:
        return {
            "reply": "Select the ROOT paper to remove, or pass root_id in context.",
            "graph_write": False,
            "error": True,
        }
    if not _root_is_gist_only(ctx, str(root_id)):
        return {
            "reply": "This paper has intradoc concepts—use delete_intradoc on concepts or the intradoc ROOT.",
            "graph_write": False,
            "error": True,
        }
    try:
        ctx.store.delete_node(str(root_id), force=True)
    except Exception as exc:  # noqa: BLE001
        return {"reply": str(exc), "graph_write": False, "error": True}
    turn_id = context.get("turn_id")
    if turn_id:
        from app.agents.turn.journal import append_turn_effect

        append_turn_effect(
            ctx.thread_id,
            turn_id=str(turn_id),
            kind="gist",
            forward={"root_id": None},
            inverse={"root_id": str(root_id)},
        )
    return {
        "reply": "ROOT removed from the graph.",
        "graph_write": True,
        "root_id": str(root_id),
    }


def _update_gist(ctx: ToolContext, text: str, context: dict) -> dict:
    root_id = dispatch_root_id(context, store=ctx.store, project_id=ctx.project_id)
    if not root_id:
        return {
            "reply": "Select the ROOT gist to update, or pass root_id in the plan.",
            "graph_write": False,
            "error": True,
        }
    if not _root_is_gist_only(ctx, str(root_id)):
        return {
            "reply": "This ROOT has intradoc concepts—use update_intradoc instead.",
            "graph_write": False,
            "error": True,
        }
    node = ctx.store.get_node(str(root_id))
    fields = context.get("custom_fields") or {}
    decision = context.get("supervisor_decision") or {}
    user_request = _user_revision_request(text, decision, fields)
    proj = ctx.store.get_project(ctx.project_id)
    _job_checkpoint(context)
    payload: GistRootPayload = get_chains().gist_revise.invoke(
        {
            "project_scope": (proj.introduction or "")[:1000],
            "old_title": node.title or "",
            "old_gist": node.description or "",
            "user_request": user_request,
        }
    )
    return _commit_gist(
        ctx,
        context,
        root_id=str(root_id),
        title=payload.title,
        gist=payload.gist,
        source_uri=node.source_uri,
    )


def _create_gist(ctx: ToolContext, text: str, context: dict) -> dict:
    fields = context.get("custom_fields") or {}
    decision = context.get("supervisor_decision") or {}
    proj = ctx.store.get_project(ctx.project_id)
    project_scope = (proj.introduction or "")[:1000]
    draft_or_err = build_ingest_draft(
        ctx,
        decision=decision,
        fields=fields,
        utterance=text,
        worker_context=context,
        project_scope=project_scope,
        checkpoint=lambda: _job_checkpoint(context),
    )
    if isinstance(draft_or_err, dict):
        return draft_or_err
    _job_checkpoint(context)
    payload: GistRootPayload = get_chains().gist_finalize.invoke(
        {
            "project_scope": project_scope,
            "draft_summary": draft_or_err.draft_summary,
            "source_title": draft_or_err.source_title_hint,
            "source_url": draft_or_err.source_uri,
            "title_hint": draft_or_err.source_title_hint,
        }
    )
    existing_root_id = draft_or_err.existing_root_id or dispatch_root_id(
        context, store=ctx.store, project_id=ctx.project_id
    )
    return _commit_gist(
        ctx,
        context,
        root_id=existing_root_id,
        title=payload.title,
        gist=payload.gist,
        source_uri=draft_or_err.source_uri or None,
    )


def _commit_gist(
    ctx: ToolContext,
    context: dict,
    *,
    root_id: str | None,
    title: str,
    gist: str,
    source_uri: str | None,
) -> dict:
    _job_checkpoint(context)
    committed = apply_gist_root(
        ctx,
        payload={
            "title": title,
            "gist": gist,
            "source_uri": source_uri,
            "root_id": root_id,
        },
        thread_id=ctx.thread_id,
        turn_id=context.get("turn_id"),
    )
    out: dict[str, Any] = {
        "reply": committed.get("reply", "ROOT gist saved."),
        "source_summary": gist,
        "source_title": title,
        "gist_saved": True,
        "graph_write": True,
        "result": committed.get("result"),
    }
    if source_uri:
        out["source_url"] = source_uri
    return out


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
    return "\n".join(parts) if parts else "Revise the gist per the user's latest message."


# Back-compat for tests importing map-reduce helper from workers package.
def _summarize_source(text: str, **kwargs: Any) -> str:
    from app.ingest.gist_pipeline import summarize_source_text

    return summarize_source_text(text, **kwargs)
