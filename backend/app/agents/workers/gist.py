"""Gist worker — summarize sources and commit ROOT gists."""

from __future__ import annotations

import time

from langchain_text_splitters import RecursiveCharacterTextSplitter

from app.agents.routing.source_reference import resolve_source_reference
from app.agents.workers._support import (
    _content_hash_for_text,
    _document_title,
    _job_checkpoint,
    _resolve_structure_for_text,
)
from app.config import settings
from app.db import ToolContext
from app.errors import NotFoundError
from app.ingest.document_structure import text_from_sections
from app.llm import get_chains
from app.llm.budget import passage_chunk_size_chars
from app.models import NodeKind
from app.services.phase_timing import log_phase
from app.tools import fetch as fetch_tool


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
    """Summarize sources and commit or update ROOT gists (gist tools + LLM chains).

    Handles Supervisor intents: ``delete_gist``, ``update_gist``, and ``create_gist``. Resolves links via ``resolve_source_reference`` and ``fetch_tool``,
    structures text with ``resolve_document_structure`` (gist sections), then hierarchical
    ``get_chains().gist_draft`` map-reduce via ``_summarize_source``. Commits through
    ``artifact_commit.apply_gist_root``; delete uses ``reorg.delete_node``.

    Args:
        ctx: Tool execution context.
        text: User utterance.
        context: Turn context including ``supervisor_decision`` and ``custom_fields``.

    Returns:
        Worker output dict (reply, graph_write, source_* fields, errors).
    """
    _job_checkpoint(context)
    fields = context.get("custom_fields") or {}
    decision = context.get("supervisor_decision") or {}
    intent = decision.get("intent")
    if intent == "delete_gist":
        from app.agents.routing.dispatch_context import dispatch_root_id
        from app.tools import reorg as reorg_tools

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
            reorg_tools.delete_node(ctx, node_id=str(root_id))
        except Exception as exc:  # noqa: BLE001 - surface store policy errors to the user
            return {"reply": str(exc), "graph_write": False, "error": True}
        turn_id = context.get("turn_id")
        if turn_id:
            from app.agents.turn.journal import append_turn_effect

            append_turn_effect(
                ctx.thread_id,
                turn_id=str(turn_id),
                kind="gist_root",
                forward={"root_id": None},
                inverse={"root_id": str(root_id)},
            )
        return {
            "reply": "ROOT removed from the graph.",
            "graph_write": True,
            "root_id": str(root_id),
        }
    if intent == "update_gist":
        from app.agents.routing.dispatch_context import dispatch_root_id

        root_id = dispatch_root_id(context, store=ctx.store, project_id=ctx.project_id)
        if root_id:
            if not _root_is_gist_only(ctx, str(root_id)):
                return {
                    "reply": "This ROOT has intradoc concepts—use update_intradoc instead.",
                    "graph_write": False,
                    "error": True,
                }
            from app.agents.jobs.artifact_commit import apply_gist_root

            gist_text = (
                fields.get("gist") or decision.get("content") or decision.get("title") or text
            ).strip()
            title = decision.get("title") or fields.get("title") or "Untitled source"
            committed = apply_gist_root(
                ctx,
                payload={
                    "title": title,
                    "gist": gist_text,
                    "root_id": root_id,
                    "source_uri": fields.get("url"),
                },
                thread_id=ctx.thread_id,
                turn_id=context.get("turn_id"),
            )
            return {
                "reply": committed.get("reply", "ROOT gist updated."),
                "gist_saved": True,
                "graph_write": True,
                "result": committed.get("result"),
            }
    proj = ctx.store.get_project(ctx.project_id)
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

    source_text = str(fields.get("raw_text") or "").strip()
    source_title = str(decision.get("title") or fields.get("title") or "").strip()
    content_hash = ""
    if source.url:
        _job_checkpoint(context)
        fetched = fetch_tool.fetch_normalized_text(ctx, source.url)
        source_text = (fetched.get("text") or "").strip()
        content_hash = str(fetched.get("content_hash") or "")
        if not source_text:
            return {
                "reply": (
                    "I couldn't extract readable text from that source, so I haven't made a "
                    "summary. Please check the link or send the document text."
                ),
                "source_url": source.url,
                "source_error": fetched.get("error") or "empty_document",
                "graph_write": False,
                "error": True,
            }
        source_title = source_title or _document_title(source_text)
    elif source_text:
        content_hash = _content_hash_for_text(source_text)

    if source_text:
        _job_checkpoint(context)
        if not content_hash:
            content_hash = _content_hash_for_text(source_text)
        structure, _structure_ms = _resolve_structure_for_text(
            source_text,
            content_hash,
            purpose="gist",
            worker_context=context,
            utterance=text,
            project_id=ctx.project_id,
            thread_id=ctx.thread_id,
            checkpoint=lambda: _job_checkpoint(context),
        )
        gist_body = text_from_sections(source_text, structure.sections, flag="include_for_gist")
        summarize_text = gist_body.strip() or source_text
        gist_text = _summarize_source(
            summarize_text,
            source_title=source_title,
            source_url=source.url or "",
            project_scope=(proj.introduction or "")[:1000],
            checkpoint=lambda: _job_checkpoint(context),
        )
        if not gist_text:
            return {
                "reply": "I couldn't produce a grounded summary from the extracted source text.",
                "source_url": source.url,
                "source_error": "empty_summary",
                "graph_write": False,
                "error": True,
            }
    else:
        gist_text = ""

    if not gist_text and (fields.get("gist") or decision.get("content")):
        gist_text = (fields.get("gist") or decision.get("content") or text).strip()
    title = decision.get("title") or fields.get("title") or source_title or "Untitled source"

    if not gist_text:
        return {
            "reply": "Share a document link or excerpt and I'll summarize that source.",
            "graph_write": False,
            "error": True,
        }
    title = source_title or "Untitled source"
    _job_checkpoint(context)
    from app.agents.jobs.artifact_commit import apply_gist_root
    from app.agents.routing.dispatch_context import dispatch_root_id

    existing_root_id = dispatch_root_id(context, store=ctx.store, project_id=ctx.project_id)
    if not existing_root_id and source.url:
        existing_root_id = next(
            (
                node.id
                for node in ctx.store.list_nodes(ctx.project_id)
                if node.node_kind.value == "ROOT" and node.source_uri == source.url
            ),
            None,
        )
    payload = {
        "title": title,
        "gist": gist_text,
        "source_uri": source.url or fields.get("url") or fields.get("arxiv_id"),
        "root_id": existing_root_id,
    }
    committed = apply_gist_root(
        ctx,
        payload=payload,
        thread_id=ctx.thread_id,
        turn_id=context.get("turn_id"),
    )
    return {
        "reply": committed.get("reply", "ROOT gist saved."),
        "source_summary": gist_text,
        "source_title": title,
        "source_url": source.url,
        "gist_saved": True,
        "graph_write": True,
        "result": committed.get("result"),
    }


def _summarize_source(
    text: str,
    *,
    source_title: str,
    source_url: str,
    project_scope: str,
    checkpoint=None,
) -> str:
    """Summarize long documents hierarchically within the configured LLM context budget."""
    pipeline_start = time.perf_counter()
    chain = get_chains().gist_draft
    chunk_size = max(2000, passage_chunk_size_chars())
    splitter = RecursiveCharacterTextSplitter(
        chunk_size=chunk_size,
        chunk_overlap=min(300, chunk_size // 10),
    )
    chunks = splitter.split_text(text)
    concurrency = max(1, settings.GIST_SUMMARY_CONCURRENCY)
    map_calls = 0
    reduce_calls = 0

    def summarize(part: str, stage: str) -> str:
        """Run a single ``gist_draft`` map or reduce call for one text part."""
        nonlocal map_calls, reduce_calls
        if checkpoint:
            checkpoint()
        map_calls += 1
        result = chain.invoke(
            {
                "text": part,
                "project_scope": project_scope,
                "source_title": source_title,
                "source_url": source_url,
                "summary_stage": stage,
            }
        )
        if checkpoint:
            checkpoint()
        return str(result or "").strip()

    def summarize_batch(batch: list[tuple[int, str]]) -> list[str]:
        """Summarize multiple chunks with ``gist_draft.batch`` under configured concurrency."""
        nonlocal map_calls
        if not batch:
            return []
        if len(batch) == 1:
            index, chunk = batch[0]
            return [summarize(chunk, f"Summarize source excerpt {index + 1} of {len(chunks)}.")]
        inputs = [
            {
                "text": chunk,
                "project_scope": project_scope,
                "source_title": source_title,
                "source_url": source_url,
                "summary_stage": f"Summarize source excerpt {index + 1} of {len(chunks)}.",
            }
            for index, chunk in batch
        ]
        if checkpoint:
            checkpoint()
        map_calls += len(batch)
        results = chain.batch(inputs, config={"max_concurrency": concurrency})
        if checkpoint:
            checkpoint()
        return [str(result or "").strip() for result in results]

    if len(chunks) == 1:
        out = summarize(chunks[0], "Summarize the complete source document.")
        log_phase(
            "gist",
            "summarize_complete",
            (time.perf_counter() - pipeline_start) * 1000,
            gist_map_calls=map_calls,
            gist_reduce_calls=reduce_calls,
            gist_chunks=1,
        )
        return out

    summaries: list[str] = []
    indexed = list(enumerate(chunks))
    for start in range(0, len(indexed), concurrency):
        batch = indexed[start : start + concurrency]
        summaries.extend(summarize_batch(batch))
    summaries = [summary for summary in summaries if summary]
    if not summaries:
        return ""

    while len("\n\n".join(summaries)) > chunk_size:
        groups = splitter.split_text("\n\n".join(summaries))
        reduce_calls += len(groups)
        next_summaries: list[str] = []
        group_indexed = list(enumerate(groups))
        for start in range(0, len(group_indexed), concurrency):
            batch = group_indexed[start : start + concurrency]
            if len(batch) == 1:
                _, group = batch[0]
                next_summaries.append(
                    summarize(group, "Consolidate these source-derived section summaries.")
                )
            else:
                inputs = [
                    {
                        "text": group,
                        "project_scope": project_scope,
                        "source_title": source_title,
                        "source_url": source_url,
                        "summary_stage": "Consolidate these source-derived section summaries.",
                    }
                    for _, group in batch
                ]
                if checkpoint:
                    checkpoint()
                map_calls += len(batch)
                merged = chain.batch(inputs, config={"max_concurrency": concurrency})
                if checkpoint:
                    checkpoint()
                next_summaries.extend(str(r or "").strip() for r in merged)
        summaries = [s for s in next_summaries if s]
        if len(summaries) <= 1:
            break
    final = summarize(
        "\n\n".join(summaries),
        "Synthesize these source-derived section summaries into one concise whole-document gist.",
    )
    log_phase(
        "gist",
        "summarize_complete",
        (time.perf_counter() - pipeline_start) * 1000,
        gist_map_calls=map_calls,
        gist_reduce_calls=reduce_calls,
        gist_chunks=len(chunks),
    )
    return final
