"""Ingest pipeline: fetch, structure, and worker-specific LLM prep (gist + intradoc)."""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from langchain_text_splitters import RecursiveCharacterTextSplitter

from app.agents.workers._support import (
    _content_hash_for_text,
    _document_title,
    _resolve_structure_for_text,
)
from app.config import settings
from app.db import ToolContext
from app.ingest.document_structure import text_from_sections
from app.llm import get_chains
from app.llm.budget import passage_chunk_size_chars
from app.services.phase_timing import log_phase
from app.tools import fetch as fetch_tool


@dataclass
class GistIngestDraft:
    draft_summary: str
    source_uri: str
    source_title_hint: str
    existing_root_id: str | None


@dataclass
class IntradocAnalysisResult:
    concepts: list[dict[str, Any]]
    passages: list[dict[str, Any]]
    doc_description: str
    doc_type: str
    source_title: str
    pending_url: str | None
    content_hash: str
    root_id_hint: str | None


def build_ingest_draft(
    ctx: ToolContext,
    *,
    decision: dict[str, Any],
    fields: dict[str, Any],
    utterance: str,
    worker_context: dict[str, Any],
    project_scope: str,
    checkpoint: Callable[[], None] | None,
) -> GistIngestDraft | dict[str, Any]:
    """Build draft summary from ``gist_ingest_mode`` on the materialized route."""
    mode = decision.get("gist_ingest_mode")
    if mode == "title_body":
        body = str(decision.get("content") or "").strip()
        title_hint = str(decision.get("title") or fields.get("title") or "").strip()
        if not body:
            return _job_error("job_context_incomplete", "Missing gist body on title_body route.")
        return GistIngestDraft(
            draft_summary=body,
            source_uri=str(fields.get("url") or fields.get("arxiv_id") or ""),
            source_title_hint=title_hint,
            existing_root_id=None,
        )

    if mode == "raw_text":
        source_text = str(fields.get("raw_text") or "").strip()
        if not source_text:
            return _job_error("job_context_incomplete", "Missing raw_text for ingest route.")
        return _ingest_from_text(
            ctx,
            source_text=source_text,
            source_url="",
            source_title_hint=str(decision.get("title") or fields.get("title") or "").strip(),
            utterance=utterance,
            worker_context=worker_context,
            project_scope=project_scope,
            checkpoint=checkpoint,
        )

    if mode == "url":
        source_url = str(decision.get("source_reference") or "").strip()
        if not source_url:
            return _job_error("job_context_incomplete", "Missing source_reference on url route.")
        if checkpoint:
            checkpoint()
        fetched = fetch_tool.fetch_normalized_text(ctx, source_url)
        source_text = (fetched.get("text") or "").strip()
        if not source_text:
            return {
                "reply": (
                    "I couldn't extract readable text from that source, so I haven't made a "
                    "summary. Please check the link or send the document text."
                ),
                "source_url": source_url,
                "source_error": fetched.get("error") or "empty_document",
                "graph_write": False,
                "error": True,
            }
        title_hint = str(decision.get("title") or fields.get("title") or "").strip()
        title_hint = title_hint or _document_title(source_text)
        existing = _root_id_for_url(ctx, source_url)
        draft = _ingest_from_text(
            ctx,
            source_text=source_text,
            source_url=source_url,
            source_title_hint=title_hint,
            utterance=utterance,
            worker_context=worker_context,
            project_scope=project_scope,
            checkpoint=checkpoint,
        )
        if isinstance(draft, dict):
            return draft
        draft.source_uri = source_url
        draft.existing_root_id = existing
        return draft

    return _job_error(
        "job_context_incomplete",
        "Gist create job is missing materialized ingest mode.",
    )


def _ingest_from_text(
    ctx: ToolContext,
    *,
    source_text: str,
    source_url: str,
    source_title_hint: str,
    utterance: str,
    worker_context: dict[str, Any],
    project_scope: str,
    checkpoint: Callable[[], None] | None,
) -> GistIngestDraft | dict[str, Any]:
    content_hash = _content_hash_for_text(source_text)
    if checkpoint:
        checkpoint()
    structure, _structure_ms = _resolve_structure_for_text(
        source_text,
        content_hash,
        purpose="gist",
        worker_context=worker_context,
        utterance=utterance,
        project_id=ctx.project_id,
        thread_id=ctx.thread_id,
        checkpoint=checkpoint,
    )
    gist_body = text_from_sections(source_text, structure.sections, flag="include_for_gist")
    summarize_text = gist_body.strip() or source_text
    gist_text = summarize_source_text(
        summarize_text,
        source_title=source_title_hint,
        source_url=source_url,
        project_scope=project_scope,
        checkpoint=checkpoint,
    )
    if not gist_text:
        return {
            "reply": "I couldn't produce a grounded summary from the extracted source text.",
            "source_url": source_url or None,
            "source_error": "empty_summary",
            "graph_write": False,
            "error": True,
        }
    return GistIngestDraft(
        draft_summary=gist_text,
        source_uri=source_url,
        source_title_hint=source_title_hint,
        existing_root_id=None,
    )


def summarize_source_text(
    text: str,
    *,
    source_title: str,
    source_url: str,
    project_scope: str,
    checkpoint: Callable[[], None] | None = None,
) -> str:
    """Map-reduce ``gist_summarize`` chain over extracted source text."""
    pipeline_start = time.perf_counter()
    chain = get_chains().gist_summarize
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


def build_intradoc_analysis(
    ctx: ToolContext,
    *,
    decision: dict[str, Any],
    fields: dict[str, Any],
    utterance: str,
    worker_context: dict[str, Any],
    checkpoint: Callable[[], None] | None,
    root_id_hint: str | None = None,
) -> IntradocAnalysisResult | dict[str, Any]:
    """Run structure + map-reduce intradoc chain from materialized ``intradoc_ingest_mode``."""
    mode = decision.get("intradoc_ingest_mode")
    title_default = str(decision.get("title") or fields.get("title") or "Document").strip()
    gist_text = str(fields.get("gist") or "").strip()

    if mode == "url":
        source_url = str(decision.get("source_reference") or "").strip()
        if not source_url:
            return _job_error("job_context_incomplete", "Missing source_reference on url route.")
        fetched = fetch_source_text(ctx, source_url, checkpoint=checkpoint)
        if isinstance(fetched, dict):
            return fetched
        doc_text, content_hash, pending_url = fetched
        source_title = title_default or _document_title(doc_text) or "Document"
    elif mode in ("raw_text", "anchor_root"):
        doc_text = str(fields.get("raw_text") or "").strip()
        if not doc_text:
            return _job_error("job_context_incomplete", "Missing raw_text for intradoc ingest.")
        content_hash = _content_hash_for_text(doc_text)
        pending_url = None
        source_title = title_default or _document_title(doc_text) or "Document"
        if mode == "anchor_root" and not root_id_hint:
            return _job_error(
                "job_context_incomplete",
                "anchor_root intradoc requires a ROOT id on the route or context.",
            )
    else:
        return _job_error(
            "job_context_incomplete",
            "Intradoc create job is missing materialized ingest mode.",
        )

    structure, _structure_ms = structure_for_purpose(
        doc_text,
        content_hash,
        purpose="intradoc",
        worker_context=worker_context,
        utterance=utterance,
        project_id=ctx.project_id,
        thread_id=ctx.thread_id,
        checkpoint=checkpoint,
    )
    intradoc_body = text_from_sections(doc_text, structure.sections, flag="include_for_intradoc")
    analyze_text = intradoc_body.strip() or doc_text
    if checkpoint:
        checkpoint()
    analysis = get_chains().intradoc.invoke(
        {
            "text": analyze_text,
            "doc_title": source_title,
            "user_intent": utterance,
            "structure_sections": [s.model_dump() for s in structure.sections],
            "gist_text": gist_text,
            "checkpoint": checkpoint,
        }
    )
    concepts = list(analysis.get("concepts") or [])
    if not concepts:
        return {
            "reply": "I couldn't extract grounded concepts from that document, so nothing was committed.",
            "source_url": pending_url,
            "error": True,
            "graph_write": False,
        }
    return IntradocAnalysisResult(
        concepts=concepts,
        passages=list(analysis.get("passages") or []),
        doc_description=str(analysis.get("doc_description") or ""),
        doc_type=str(analysis.get("doc_type") or "paper"),
        source_title=source_title,
        pending_url=pending_url,
        content_hash=content_hash,
        root_id_hint=root_id_hint if mode == "anchor_root" else None,
    )


def fetch_source_text(
    ctx: ToolContext,
    source_url: str,
    *,
    checkpoint: Callable[[], None] | None,
) -> tuple[str, str, str] | dict[str, Any]:
    """Fetch normalized document text; return (text, content_hash, url) or worker error dict."""
    if checkpoint:
        checkpoint()
    fetched = fetch_tool.fetch_normalized_text(ctx, source_url)
    source_text = (fetched.get("text") or "").strip()
    if not source_text:
        return {
            "reply": (
                "I couldn't extract readable text from that source, so I haven't staged an "
                "analysis. Please check the link or send the document text."
            ),
            "source_url": source_url,
            "source_error": fetched.get("error") or "empty_document",
            "graph_write": False,
            "error": True,
        }
    content_hash = str(fetched.get("content_hash") or _content_hash_for_text(source_text))
    resolved_url = str(fetched.get("url") or source_url)
    return source_text, content_hash, resolved_url


def structure_for_purpose(
    source_text: str,
    content_hash: str,
    *,
    purpose: str,
    worker_context: dict[str, Any],
    utterance: str,
    project_id: str,
    thread_id: str,
    checkpoint: Callable[[], None] | None,
) -> tuple[Any, float]:
    """Thin wrapper over document structure resolution for gist/intradoc ingest."""
    return _resolve_structure_for_text(
        source_text,
        content_hash,
        purpose=purpose,
        worker_context=worker_context,
        utterance=utterance,
        project_id=project_id,
        thread_id=thread_id,
        checkpoint=checkpoint,
    )


def _root_id_for_url(ctx: ToolContext, url: str) -> str | None:
    for node in ctx.store.list_nodes(ctx.project_id):
        if node.node_kind.value == "ROOT" and node.source_uri == url:
            return node.id
    return None


def _job_error(code: str, reply: str) -> dict[str, Any]:
    return {
        "reply": reply,
        "graph_write": False,
        "error": True,
        "source_error": code,
    }
