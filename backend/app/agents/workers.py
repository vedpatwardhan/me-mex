"""Headless worker handlers — LLM via `get_chains().*.invoke()` only."""

from __future__ import annotations

import hashlib
import json
import logging
import time
from typing import Any

from langchain_text_splitters import RecursiveCharacterTextSplitter

from app.agents.context_preprocessor import apply_custom_fields_to_text
from app.agents.dispatch_materializer import ordered_field_references
from app.agents.routing_payload import build_structure_session_context, slim_routing_context
from app.agents.source_reference import resolve_source_reference
from app.agents.supervisor_plan_contract import (
    reconcile_primary_worker_dispatch_tasks,
    repair_job_control_targets,
    repair_status_only_route,
    routing_binding_hints,
    structural_block_phantom_reorg,
    structural_expand_dual_worker_from_route_targets,
    structural_multi_url_dispatch_fallback,
    structural_pinned_root_single_target_link,
    supervisor_completion_floor,
    supervisor_max_tokens,
)
from app.config import settings
from app.db import Store, ToolContext
from app.errors import NotFoundError
from app.ingest.document_structure import resolve_document_structure, text_from_sections
from app.llm import get_chains
from app.llm.budget import passage_chunk_size_chars
from app.llm.schemas import DispatchTask, WorkerRoute
from app.services.decision_scorer import ScorerNode, get_decision_scorer
from app.services.decision_trace_context import decision_trace_scope
from app.services.phase_timing import log_phase
from app.tools import dock, gist, link, reorg, staging
from app.tools import fetch as fetch_tool

_log = logging.getLogger("memex.v2.workers")


def _authoritative_custom_field_route(text: str, fields: dict[str, Any]) -> WorkerRoute | None:
    """Prompt contract: force_* and promote_todo_id override Supervisor without an LLM call."""
    if fields.get("force_gist_commit"):
        source = resolve_source_reference(text, fields)
        return WorkerRoute(
            worker="gist",
            intent="commit_gist",
            dispatch=True,
            title=fields.get("title"),
            content=fields.get("gist"),
            source_field=source.field_name or None,
            source_reference=source.url or None,
        )
    if fields.get("force_scope_commit"):
        return WorkerRoute(
            worker="project_scope",
            intent="scope_conversation",
            dispatch=True,
            content=fields.get("scope") or text,
        )
    todo_id = fields.get("promote_todo_id")
    if todo_id:
        return WorkerRoute(
            worker="scratch",
            intent="promote_todo",
            dispatch=True,
            target_id=str(todo_id),
        )
    raw = str(fields.get("raw_text") or "").strip()
    root_id = fields.get("root_id")
    if raw and root_id:
        lower = text.casefold()
        if any(marker in lower for marker in ("deep read", "staging", "intradoc")):
            return WorkerRoute(
                worker="intradoc",
                intent="source_analysis",
                dispatch=True,
                root_id=str(root_id),
            )
    return None


def _job_checkpoint(context: dict[str, Any] | None) -> None:
    checkpoint = ((context or {}).get("_job_control") or {}).get("checkpoint")
    if callable(checkpoint):
        checkpoint()


def _scorer_node(store: Store, node_id: str) -> ScorerNode:
    node = store.get_node(node_id)
    return ScorerNode(
        id=node.id,
        title=node.title,
        node_kind=node.node_kind.value,
        gist=node.description or "",
        description=node.description or "",
    )


def enrich_scope_conversation_dispatch(decision: WorkerRoute) -> WorkerRoute:
    """Promote substantive scope proposals to dispatch=True (supervisor may omit the bit)."""
    scope_candidate = str(decision.content or "").strip()
    if (
        decision.worker == "project_scope"
        and decision.intent == "scope_conversation"
        and len(scope_candidate) >= 100
    ):
        return decision.model_copy(update={"dispatch": True})
    return decision


def reconcile_supervisor_source_fields(
    decision: WorkerRoute,
    *,
    text: str,
    fields: dict,
) -> WorkerRoute:
    needs_source = decision.intent in {"source_summary", "source_analysis"} or (
        decision.intent == "commit_gist" and not (decision.content or fields.get("gist"))
    )
    has_raw_source = bool(str(fields.get("raw_text") or "").strip())
    if not decision.dispatch_tasks:
        url_rows = ordered_field_references(fields)
        if len(url_rows) >= 2 and decision.worker == "conversation":
            return decision.model_copy(update={"source_error": None})
        source = resolve_source_reference(
            text,
            fields,
            selected_reference=decision.source_reference,
            selected_field=decision.source_field,
        )
        if source.error:
            return decision.model_copy(
                update={"source_reference": None, "source_error": source.error}
            )
        if source.url:
            return decision.model_copy(update={"source_reference": source.url})
        if needs_source and not has_raw_source:
            return decision.model_copy(
                update={
                    "source_error": (
                        "The selected source field doesn't contain a readable link or arXiv ID."
                    )
                }
            )
    return decision


def parse_supervisor_invoke_result(result: Any) -> WorkerRoute:
    if isinstance(result, WorkerRoute):
        return result.model_copy(update={"source_error": None})
    worker = str(result if isinstance(result, str) else result.worker)
    return WorkerRoute(
        worker=worker,
        dispatch=worker not in {"conversation"},
    )


def supervisor_route_on_invoke_failure() -> WorkerRoute:
    return WorkerRoute(worker="conversation", intent="conversation", dispatch=False)


def route_intent(text: str, context: dict, project: Any) -> WorkerRoute:
    fields = context.get("custom_fields") or {}
    intro = (project.introduction or "").strip()
    routing_context = {
        **context,
        "project_scope_status": "committed" if intro else "unset",
        "scope_approval_pending": bool(context.get("scope_approval_pending")),
    }
    hints = routing_binding_hints(routing_context)
    url_field_count = len(hints.get("url_field_rows") or [])
    if fields.get("root_id"):
        routing_context["pinned_root_id"] = str(fields["root_id"])
    else:
        focus = ((context.get("routing_memory") or {}).get("focus_root") or {}).get("id")
        if focus:
            routing_context["pinned_root_id"] = str(focus)
    planning_contract = {
        "url_field_count": url_field_count,
        "multi_url_requires_dispatch_tasks": url_field_count >= 2,
        "dispatch_tasks_chain_examples": [
            "gist source_summary then link with target_ids for named hub",
            "intradoc source_analysis then link to graph target",
            "link then reorg on crowded_hub_rows target_id",
        ],
    }
    routing_context["planning_contract"] = planning_contract
    forced = _authoritative_custom_field_route(text, fields)
    if forced is not None:
        return forced
    pinned_link = structural_pinned_root_single_target_link(fields, routing_context)
    if pinned_link is not None:
        return pinned_link
    payload = json.dumps(
        {
            "text": text,
            "context": slim_routing_context(routing_context),
            "routing_binding_hints": hints,
            "planning_contract": planning_contract,
        },
        ensure_ascii=False,
    )
    try:
        result = get_chains().supervisor.invoke(
            {
                "text": text,
                "context": routing_context,
                "project_scope": intro if intro else "(empty)",
                "introduction": intro,
                "payload": payload,
                "supervisor_max_tokens": max(
                    supervisor_max_tokens(routing_context),
                    supervisor_completion_floor(),
                ),
            }
        )
    except Exception:  # noqa: BLE001 - routing failure must not swallow the conversation turn
        _log.exception("Supervisor routing failed; falling back to conversation-only")
        decision = supervisor_route_on_invoke_failure()
    else:
        decision = parse_supervisor_invoke_result(result)

    if (
        not decision.dispatch_tasks
        and decision.dispatch
        and decision.worker in {"gist", "intradoc"}
        and url_field_count == 1
    ):
        retry_payload = json.dumps(
            {
                **json.loads(payload),
                "dispatch_plan_retry": True,
                "retry_instruction": (
                    "If the user asked for more than one background job in the same turn "
                    "(e.g. summarize or deep-read AND link/connect to a graph node), "
                    "respond with dispatch_tasks listing each job in order. "
                    "Set target_ids on the link task from graph_candidates."
                ),
            },
            ensure_ascii=False,
        )
        try:
            retry_result = get_chains().supervisor.invoke(
                {
                    "text": text,
                    "context": routing_context,
                    "project_scope": intro if intro else "(empty)",
                    "introduction": intro,
                    "payload": retry_payload,
                    "supervisor_max_tokens": max(
                        supervisor_max_tokens(routing_context),
                        supervisor_completion_floor(),
                    ),
                }
            )
            retry_decision = parse_supervisor_invoke_result(retry_result)
            if retry_decision.dispatch_tasks:
                tasks = list(retry_decision.dispatch_tasks)
                if not any(t.worker == decision.worker for t in tasks):
                    tasks.insert(
                        0,
                        DispatchTask(
                            worker=decision.worker,
                            intent=decision.intent,
                            dispatch=True,
                            source_field=decision.source_field,
                            source_reference=decision.source_reference,
                            title=decision.title,
                            content=decision.content,
                        ),
                    )
                decision = retry_decision.model_copy(
                    update={
                        "dispatch_tasks": tasks,
                        "multi_action": True,
                        "worker": "conversation",
                        "intent": "conversation",
                        "dispatch": False,
                    }
                )
            elif retry_decision.target_ids and not decision.target_ids:
                decision = decision.model_copy(update={"target_ids": retry_decision.target_ids})
        except Exception:  # noqa: BLE001
            _log.exception("Supervisor dispatch_plan_retry failed")

    if fields.get("force_scope_commit"):
        decision = WorkerRoute(
            worker="project_scope",
            intent="scope_conversation",
            dispatch=True,
            content=fields.get("scope") or decision.content or text,
        )

    if fields.get("promote_todo_id"):
        todo_id = str(fields["promote_todo_id"])
        decision = WorkerRoute(
            worker="scratch",
            intent="promote_todo",
            dispatch=True,
            target_id=todo_id,
        )

    decision = enrich_scope_conversation_dispatch(decision)

    decision = structural_multi_url_dispatch_fallback(decision, routing_context)
    decision = structural_expand_dual_worker_from_route_targets(decision, routing_context)
    decision = reconcile_primary_worker_dispatch_tasks(decision)
    decision = structural_block_phantom_reorg(decision, routing_context)
    decision = repair_status_only_route(decision, text)
    decision = repair_job_control_targets(decision, routing_context)

    has_raw_source = bool(str(fields.get("raw_text") or "").strip())
    needs_source = decision.intent in {"source_summary", "source_analysis"} or (
        decision.intent == "commit_gist" and not (decision.content or fields.get("gist"))
    )
    if (
        needs_source
        and not decision.dispatch_tasks
        and not (decision.source_reference or decision.source_field or has_raw_source)
    ):
        return decision.model_copy(
            update={
                "source_error": "I couldn't identify which supplied source to use. Please select or resend its link."
            }
        )

    if fields.get("force_gist_commit"):
        source = resolve_source_reference(text, fields)
        decision = WorkerRoute(
            worker="gist",
            intent="commit_gist",
            dispatch=True,
            title=fields.get("title") or decision.title,
            content=fields.get("gist") or decision.content,
            source_field=source.field_name or decision.source_field,
            source_reference=source.url or decision.source_reference,
        )

    return reconcile_supervisor_source_fields(decision, text=text, fields=fields)


def conversation_worker(
    ctx: ToolContext,
    text: str,
    *,
    context: dict | None = None,
    gist_draft: str | None = None,
) -> dict:
    if gist_draft:
        return {"reply": gist_draft, "graph_write": False}
    proj = ctx.store.get_project(ctx.project_id)
    effective = apply_custom_fields_to_text(text, context)
    reply = get_chains().conversation.invoke(
        {"text": effective, "project_scope": proj.introduction or ""}
    )
    return {"reply": reply, "graph_write": False}


def gist_worker(ctx: ToolContext, text: str, context: dict) -> dict:
    _job_checkpoint(context)
    fields = context.get("custom_fields") or {}
    decision = context.get("supervisor_decision") or {}
    intent = decision.get("intent")
    if intent == "delete_root":
        from app.tools import reorg as reorg_tools

        root_id = decision.get("root_id") or fields.get("root_id")
        if not root_id:
            return {
                "reply": "Select the ROOT paper to remove, or pass root_id in context.",
                "graph_write": False,
                "error": True,
            }
        try:
            reorg_tools.delete_node(ctx, node_id=str(root_id))
        except Exception as exc:  # noqa: BLE001 - surface store policy errors to the user
            return {"reply": str(exc), "graph_write": False, "error": True}
        turn_id = context.get("turn_id")
        if turn_id:
            from app.agents.turn_journal import append_turn_effect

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
    if intent in ("update_gist", "commit_gist"):
        root_id = decision.get("root_id") or fields.get("root_id")
        if root_id:
            from app.agents.artifact_commit import apply_gist_root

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

    explicit_commit = decision.get("intent") == "commit_gist" or fields.get("force_gist_commit")
    title = decision.get("title") or fields.get("title") or source_title or "Untitled source"
    if explicit_commit:
        gist_text = fields.get("gist") or decision.get("content") or gist_text or text

    if not gist_text:
        return {
            "reply": "Share a document link or excerpt and I'll summarize that source.",
            "graph_write": False,
            "error": True,
        }
    title = source_title or "Untitled source"
    _job_checkpoint(context)
    from app.agents.artifact_commit import apply_gist_root

    existing_root_id = decision.get("root_id") or fields.get("root_id")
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


def intradoc_worker(ctx: ToolContext, text: str, context: dict) -> dict:
    _job_checkpoint(context)
    fields = context.get("custom_fields") or {}
    decision = context.get("supervisor_decision") or {}
    root_id = fields.get("root_id")
    if not root_id:
        selected_roots = []
        for node_id in context.get("selected_node_ids") or []:
            try:
                node = ctx.store.get_node(str(node_id))
            except NotFoundError:  # A stale canvas selection should not block a deep read.
                continue
            if node.project_id == ctx.project_id and node.node_kind.value == "ROOT":
                selected_roots.append(node.id)
        if len(selected_roots) == 1:
            root_id = selected_roots[0]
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
    from app.agents.artifact_commit import apply_intra_doc_staging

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


def _document_title(text: str) -> str:
    for line in text.splitlines():
        stripped = line.strip()
        if stripped.startswith("#"):
            return stripped.lstrip("# ").strip()
    return ""


def _content_hash_for_text(text: str) -> str:
    return hashlib.sha256(text.strip().encode("utf-8")).hexdigest()[:16]


def _resolve_structure_for_text(
    text: str,
    content_hash: str,
    *,
    purpose: str,
    worker_context: dict,
    utterance: str,
    project_id: str,
    thread_id: str,
    checkpoint=None,
):
    session_context = build_structure_session_context(
        worker_context,
        current_utterance=utterance,
        project_id=project_id,
        thread_id=thread_id,
    )
    return resolve_document_structure(
        text,
        content_hash,
        purpose=purpose,  # type: ignore[arg-type]
        session_context=session_context,
        chain_invoke=lambda payload: get_chains().document_structure.invoke(payload),
        checkpoint=checkpoint,
    )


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


def link_place_worker(ctx: ToolContext, context: dict) -> dict:
    _job_checkpoint(context)
    fields = context.get("custom_fields") or {}
    decision = context.get("supervisor_decision") or {}
    intent = decision.get("intent")
    if intent in ("unlink", "update_link"):
        from app.tools import reorg as reorg_tools

        edge_id = decision.get("target_id") or fields.get("edge_id")
        if not edge_id and intent == "unlink":
            root_id = fields.get("root_id") or decision.get("root_id")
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
        if intent == "unlink":
            reorg_tools.remove_edge(ctx, edge_id=str(edge_id))
            turn_id = context.get("turn_id")
            if turn_id:
                from app.agents.turn_journal import append_turn_effect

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
    root_id = fields.get("root_id") or decision.get("root_id")
    if not root_id:
        selected_roots = [
            node_id
            for node_id in (context.get("selected_node_ids") or [])
            if _is_project_root(ctx.store, str(node_id), ctx.project_id)
        ]
        if len(selected_roots) == 1:
            root_id = selected_roots[0]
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
    from app.agents.artifact_commit import apply_placement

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


def _is_project_root(store: Store, node_id: str, project_id: str) -> bool:
    try:
        node = store.get_node(node_id)
    except NotFoundError:
        return False
    return node.project_id == project_id and node.node_kind.value == "ROOT"


def reorg_recommend_worker(ctx: ToolContext, context: dict | None = None) -> dict:
    _job_checkpoint(context)
    nodes = ctx.store.list_nodes(ctx.project_id)
    crowded = [n for n in nodes if ctx.store.degree(n.id) > settings.DEGREE_THRESHOLD]
    if not crowded:
        return {"reply": "No crowded hubs.", "graph_write": False}
    hub = crowded[0]
    neighbor_ids = ctx.store.neighbors(hub.id)[:12]
    if not neighbor_ids:
        return {"reply": "Hub has no neighbors to score.", "graph_write": False}
    by_id = {n.id: n for n in nodes}
    query = ScorerNode(
        id=hub.id,
        title=hub.title,
        node_kind=hub.node_kind.value,
        gist=hub.description or "",
        description=hub.description or "",
    )
    front = [
        ScorerNode(
            id=nid,
            title=by_id[nid].title,
            node_kind=by_id[nid].node_kind.value,
            gist=by_id[nid].description or "",
            description=by_id[nid].description or "",
        )
        for nid in neighbor_ids
        if nid in by_id
    ]
    with decision_trace_scope(ctx, "reorg_neighbor"):
        probs = get_decision_scorer().score(query, front)
    _job_checkpoint(context)
    ranked = sorted(probs.items(), key=lambda x: x[1], reverse=True)[:5]
    prop = reorg.write_reorg_proposal(
        ctx,
        proposal={
            "before": {"hub_id": hub.id},
            "after": {"split": True},
            "moves": [{"node_id": nid, "parent_id": hub.id, "score": s} for nid, s in ranked],
            "scores": ranked,
        },
    )
    preview = reorg.preview_reorg_diff(ctx, proposal_id=prop["proposal_id"])
    _job_checkpoint(context)
    approval_id = dock.enqueue_pending_approval(
        ctx,
        approval_type="reorg",
        title=f"Reorganize {hub.title}?",
        payload=preview,
    )
    return {
        "reply": "Reorg preview is ready—use Confirm reorg in the recommendations dock when you want to apply it.",
        "approval_id": approval_id,
        "approval_type": "reorg",
        "graph_write": False,
    }


def retrieval_worker(ctx: ToolContext, text: str, context: dict) -> dict:
    _job_checkpoint(context)
    fields = context.get("custom_fields") or {}
    seed = fields.get("query_node_id") or (context.get("selected_node_ids") or [None])[0]
    if not seed:
        proj_seed = ctx.store.get_project(ctx.project_id)
        seed = proj_seed.genesis_node_id or None
    if not seed:
        return {"reply": "Graph empty.", "graph_write": False}

    proj = ctx.store.get_project(ctx.project_id)
    scorer = get_decision_scorer()
    visited = {seed}
    expand: list[str] = []
    current = seed
    max_depth = settings.MAX_TRAVERSAL_DEPTH
    top_k = max(1, settings.RETRIEVAL_TRAVERSAL_TOP_K)

    for _ in range(max_depth):
        _job_checkpoint(context)
        neighbor_ids = [n for n in ctx.store.neighbors(current) if n not in visited]
        if not neighbor_ids:
            break
        query = _scorer_node(ctx.store, current)
        front = [_scorer_node(ctx.store, nid) for nid in neighbor_ids]
        with decision_trace_scope(ctx, "retrieval_expand"):
            probs = scorer.score(query, front)
        hop = sorted(probs.items(), key=lambda x: x[1], reverse=True)[:top_k]
        for nid, _ in hop:
            if nid not in visited:
                visited.add(nid)
                expand.append(nid)
        if not hop:
            break
        current = hop[0][0]

    _job_checkpoint(context)
    link.highlight_nodes(ctx, node_ids=expand + [seed])
    summary = get_chains().retrieval_summary.invoke(
        {
            "project_scope": proj.introduction or "",
            "payload": (
                f"User asked: {text}\n"
                f"Related node ids: {', '.join(expand[:8])}\n"
                "Brief summary; no graph writes."
            ),
        }
    )
    return {
        "reply": summary,
        "graph_write": False,
        "highlight": expand,
    }


def scratch_worker_with_context(ctx: ToolContext, text: str, context: dict) -> dict:
    _job_checkpoint(context)
    fields = context.get("custom_fields") or {}
    decision = context.get("supervisor_decision") or {}
    intent = decision.get("intent")
    if intent == "create_note":
        title = str(decision.get("title") or "Note")
        body = str(decision.get("content") or "")
        _job_checkpoint(context)
        out = gist.create_note(ctx, title=title, body=body)
        return {"reply": "Note created.", "result": out, "graph_write": True}
    if intent == "create_todo":
        title = str(decision.get("title") or "ToDo")
        body = str(decision.get("content") or "")
        _job_checkpoint(context)
        out = gist.create_todo(ctx, title=title, body=body)
        return {"reply": "Todo created.", "result": out, "graph_write": True}
    if intent == "promote_todo":
        todo_id = fields.get("promote_todo_id") or decision.get("target_id")
        if not todo_id:
            return {"reply": "Select the ToDo you want to promote.", "graph_write": False}
        _job_checkpoint(context)
        out = gist.promote_todo_to_concept_m(ctx, todo_id=str(todo_id))
        return {"reply": "Todo promoted.", "result": out, "graph_write": True}
    return {
        "reply": "I couldn't determine which note or ToDo action you want.",
        "graph_write": False,
    }


def job_control_worker(ctx: ToolContext, text: str, context: dict) -> dict:
    """Apply the Supervisor's selected action to an existing background job."""
    from app.agents import job_runtime

    decision = context.get("supervisor_decision") or {}
    action = decision.get("job_action")
    job_id = decision.get("target_id")
    if action not in {"pause", "resume", "cancel", "delete", "run"} or not job_id:
        return {
            "reply": "I couldn't identify which job to control. Please specify the job shown in the queue.",
            "graph_write": False,
        }
    try:
        if action == "run":
            job = job_runtime.run_pending_job(
                ctx.thread_id,
                str(job_id),
                project_id=ctx.project_id,
            )
        else:
            job = job_runtime.control_job(
                ctx.thread_id,
                str(job_id),
                str(action),
                project_id=ctx.project_id,
            )
    except ValueError as exc:
        return {"reply": str(exc), "graph_write": False, "error": True}

    worker = str(job.get("worker") or job.get("kind") or "background")
    replies = {
        "pause": f"I’ve paused the {worker} job.",
        "resume": f"I’ve resumed the {worker} job.",
        "cancel": f"I’ve cancelled the {worker} job.",
        "delete": f"I’ve removed the {worker} job from the queue.",
        "run": f"I’ve started the pending {worker} job.",
    }
    return {
        "reply": replies[str(action)],
        "job_id": str(job_id),
        "job_action": str(action),
        "job_status": job.get("status"),
        "worker": worker,
        "graph_write": False,
    }


def project_scope_worker(ctx: ToolContext, text: str, context: dict | None = None) -> dict:
    from app.agents.artifact_commit import apply_project_scope
    from app.agents.scope_proposal import (
        normalize_scope_result,
        project_scope_payload_json,
        update_scope_proposal,
    )

    context = context or {}
    _job_checkpoint(context)
    payload = json.loads(project_scope_payload_json(ctx, text, context=context))
    _job_checkpoint(context)
    raw_result = get_chains().project_scope.invoke(
        {"payload": json.dumps(payload, ensure_ascii=False)}
    )
    _job_checkpoint(context)
    result = normalize_scope_result(raw_result, payload)
    proposed = result.proposed_introduction.strip()
    if not proposed:
        return {
            "reply": "I couldn't prepare a scope update yet. Please clarify what the project covers.",
            "graph_write": False,
        }

    update_scope_proposal(ctx.thread_id, proposed)
    _job_checkpoint(context)
    committed = apply_project_scope(
        store=ctx.store,
        project_id=ctx.project_id,
        thread_id=ctx.thread_id,
        introduction=proposed,
        turn_id=context.get("turn_id"),
    )
    return {
        "reply": committed.get("reply", "Project scope updated."),
        "scope_revision_mode": result.revision_mode,
        "scope_committed": True,
        "graph_write": True,
        "proposal_preview": proposed[:400],
        "progress": committed.get("reply"),
    }
