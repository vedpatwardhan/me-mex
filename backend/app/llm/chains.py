"""
All worker LLM work — LangChain Runnable `.invoke()` only.
Workers must not import llm_gateway or call chat helpers directly.
"""

from __future__ import annotations

import json
import time
import uuid
from dataclasses import dataclass
from typing import Any

from langchain_core.prompts import ChatPromptTemplate
from langchain_core.runnables import Runnable, RunnableLambda
from langchain_text_splitters import RecursiveCharacterTextSplitter

from app.config import settings
from app.llm.budget import passage_chunk_size_chars
from app.llm.runnables import chat_llm, structured_llm
from app.llm.schemas import (
    ConsolidateResult,
    DocumentSectionSelection,
    PassageExtractResult,
    ProjectScopeResult,
)
from app.prompts import load_prompt
from app.services.phase_timing import log_phase


def _concepts_from_consolidated(
    consolidated: ConsolidateResult,
) -> list[dict[str, Any]]:
    """Assign concept ids from reduce output."""
    out: list[dict[str, Any]] = []
    for i, c in enumerate(consolidated.concepts):
        out.append(
            {
                "concept_id": f"c{i + 1}_{uuid.uuid4().hex[:6]}",
                "title": c.title,
                "description": c.description,
                "passage_indices": sorted(set(c.passage_indices)),
            }
        )
    return out


# --- Live chains (prompt | LangChain Runnable → vLLM) ---


def _prompt_json_block(obj: Any) -> str:
    """Serialize JSON for embedding in a ``ChatPromptTemplate`` system string."""
    raw = json.dumps(obj, ensure_ascii=False, indent=2)
    return raw.replace("{", "{{").replace("}", "}}")


def _supervisor_system_prompt(inp: dict) -> str:
    """Single Supervisor system prompt; per-turn facts are in the human JSON payload."""
    from app.llm.schemas.workers import format_worker_route_intent_guide

    scope = inp.get("project_scope") or ""
    return load_prompt(
        "worker_route",
        project_scope=scope,
        intent_guide=format_worker_route_intent_guide(),
    )


def _live_supervisor() -> Runnable:
    """Worker LLM: structured ``SupervisorPlan`` for Supervisor classify."""
    from app.agents.routing.supervisor_prep import supervisor_completion_floor
    from app.llm.schemas import SupervisorPlan

    def _run(inp: dict) -> SupervisorPlan:
        """Invoke prompt + structured LLM with dynamic system prompt."""
        max_tokens = int(inp.get("supervisor_max_tokens") or supervisor_completion_floor())
        prompt = ChatPromptTemplate.from_messages(
            [
                ("system", _supervisor_system_prompt(inp)),
                ("human", "{payload}"),
            ]
        )
        chain = prompt | structured_llm(
            SupervisorPlan,
            caller="Supervisor.classify",
            max_tokens=max_tokens,
            max_retries=4,
        )
        return chain.invoke(inp)

    return RunnableLambda(_run)


def _live_conversation() -> Runnable:
    """Worker LLM: free-form chat reply scoped to project introduction."""
    prompt = ChatPromptTemplate.from_messages(
        [
            ("system", load_prompt("conversation", project_scope="{project_scope}")),
            ("human", "{text}"),
        ]
    )
    return prompt | chat_llm(caller="Conversation", max_tokens=settings.CHAT_COMPLETION_MAX_TOKENS)


def _live_gist_summarize() -> Runnable:
    """Worker LLM: map/reduce excerpts from extracted source text (not graph commit)."""
    prompt = ChatPromptTemplate.from_messages(
        [
            ("system", load_prompt("gist_summarize", project_scope="{project_scope}")),
            (
                "human",
                (
                    "Summary stage: {summary_stage}\nSource title: {source_title}\n"
                    "Source URL: {source_url}\n\nExtracted source text:\n{text}"
                ),
            ),
        ]
    )
    return prompt | chat_llm(caller="Gist.summarize", max_tokens=512)


def _live_gist_finalize() -> Runnable:
    """Worker LLM: structured ROOT title + gist from a draft summary (create)."""
    from app.llm.schemas.gist import GistRootPayload

    prompt = ChatPromptTemplate.from_messages(
        [
            ("system", load_prompt("gist_finalize", project_scope="{project_scope}")),
            (
                "human",
                (
                    "Title hint: {title_hint}\nSource title: {source_title}\n"
                    "Source URL: {source_url}\n\nDraft summary:\n{draft_summary}"
                ),
            ),
        ]
    )
    return prompt | structured_llm(GistRootPayload, caller="Gist.finalize", max_tokens=768)


def _live_gist_revise() -> Runnable:
    """Worker LLM: structured ROOT title + gist revision (update)."""
    from app.llm.schemas.gist import GistRootPayload

    prompt = ChatPromptTemplate.from_messages(
        [
            ("system", load_prompt("gist_revise", project_scope="{project_scope}")),
            (
                "human",
                (
                    "Current title: {old_title}\nCurrent gist:\n{old_gist}\n\n"
                    "User revision request:\n{user_request}"
                ),
            ),
        ]
    )
    return prompt | structured_llm(GistRootPayload, caller="Gist.revise", max_tokens=768)


def _live_scope() -> Runnable:
    """Worker LLM: structured project scope revision (``ProjectScopeResult``)."""
    prompt = ChatPromptTemplate.from_messages(
        [
            ("system", load_prompt("project_scope")),
            ("human", "{payload}"),
        ]
    )
    return prompt | structured_llm(ProjectScopeResult, caller="ProjectScope", max_tokens=768)


def _live_document_structure() -> Runnable:
    """Ingest LLM: pick section ids/roles for gist or intradoc structure."""
    prompt = ChatPromptTemplate.from_messages(
        [
            ("system", load_prompt("document_structure")),
            (
                "human",
                (
                    "Purpose: {purpose}\n"
                    "Max sections: {max_sections}\n\n"
                    "Session context:\n{session_context_json}\n\n"
                    "Outline (id, level, title):\n{outline_json}\n\n"
                    "{body_block}"
                ),
            ),
        ]
    )
    return prompt | structured_llm(
        DocumentSectionSelection,
        caller="Ingest.structure",
        max_tokens=1024,
    )


def _live_retrieval_summary() -> Runnable:
    """Worker LLM: summarize retrieval context (conversation-style prompt)."""
    prompt = ChatPromptTemplate.from_messages(
        [
            ("system", load_prompt("conversation", project_scope="{project_scope}")),
            ("human", "{payload}"),
        ]
    )
    return prompt | chat_llm(
        caller="Retrieval.summary", max_tokens=settings.CHAT_COMPLETION_MAX_TOKENS
    )


def _live_intradoc() -> Runnable:
    """Ingest LLM: map-reduce passage extraction and concept consolidation."""
    map_prompt = ChatPromptTemplate.from_messages(
        [
            (
                "system",
                load_prompt("intradoc_extract_passage", doc_title="{doc_title}"),
            ),
            ("human", "{chunk_payload}"),
        ]
    )
    map_chain = map_prompt | structured_llm(
        PassageExtractResult,
        caller="Intradoc.extract",
        max_tokens=settings.LLM_COMPLETION_MAX_TOKENS,
    )

    reduce_prompt = ChatPromptTemplate.from_messages(
        [
            ("system", load_prompt("intradoc_consolidate", doc_title="{doc_title}")),
            ("human", "{reduce_payload}"),
        ]
    )
    reduce_chain = reduce_prompt | structured_llm(
        ConsolidateResult,
        caller="Intradoc.consolidate",
        max_tokens=settings.CONSOLIDATION_MAX_TOKENS,
        max_retries=1,
    )

    def _intradoc(inputs: dict[str, Any]) -> dict[str, Any]:
        """Split text, batch map extractions, hierarchical reduce, emit commit-shaped dict."""
        pipeline_start = time.perf_counter()
        text = inputs.get("text") or ""
        doc_title = inputs.get("doc_title") or "Document"
        user_intent = inputs.get("user_intent") or ""
        checkpoint = inputs.get("checkpoint")
        if callable(checkpoint):
            checkpoint()
        map_calls = 0
        reduce_calls = 0
        map_ms = 0.0
        reduce_ms = 0.0
        splitter = RecursiveCharacterTextSplitter(
            chunk_size=passage_chunk_size_chars(),
            chunk_overlap=0,
            separators=["\n\n", "\n", " ", ""],
        )
        chunks = splitter.split_text(text.strip()) if text.strip() else [""]
        map_inputs = [
            {
                "doc_title": doc_title,
                "chunk_payload": json.dumps(
                    {
                        "passage_index": i,
                        "user_intent": user_intent,
                        "passage": chunk,
                    },
                    ensure_ascii=False,
                ),
            }
            for i, chunk in enumerate(chunks)
        ]
        concurrency = max(1, settings.INGEST_EXTRACTION_CONCURRENCY)
        raw_concepts: list[dict[str, Any]] = []
        for start in range(0, len(map_inputs), concurrency):
            if callable(checkpoint):
                checkpoint()
            batch = map_inputs[start : start + concurrency]
            map_batch_start = time.perf_counter()
            mapped: list[PassageExtractResult] = map_chain.batch(
                batch,
                config={"max_concurrency": concurrency},
            )
            map_ms += (time.perf_counter() - map_batch_start) * 1000
            map_calls += len(batch)
            for offset, result in enumerate(mapped):
                passage_index = start + offset
                raw_concepts.extend(
                    {
                        "raw_concept_id": f"{passage_index}:{concept.idx}",
                        "title": concept.title,
                        "description": concept.description,
                        "passage_indices": [passage_index],
                    }
                    for concept in result.concepts
                )
            if callable(checkpoint):
                checkpoint()

        def reduce_group(
            concepts: list[dict[str, Any]], section_summaries: list[str]
        ) -> ConsolidateResult:
            """Single reduce LLM call merging a batch of raw concepts."""
            nonlocal reduce_calls, reduce_ms
            if callable(checkpoint):
                checkpoint()
            payload = json.dumps(
                {
                    "user_intent": user_intent,
                    "section_summaries": section_summaries,
                    "raw_concepts": concepts,
                },
                ensure_ascii=False,
            )
            reduce_start = time.perf_counter()
            result: ConsolidateResult = reduce_chain.invoke(
                {"doc_title": doc_title, "reduce_payload": payload}
            )
            reduce_ms += (time.perf_counter() - reduce_start) * 1000
            reduce_calls += 1
            if callable(checkpoint):
                checkpoint()
            return result

        group_size = 12
        reduce_levels = 0
        if not raw_concepts:
            consolidated = ConsolidateResult(doc_description="", concepts=[])
        else:
            current = raw_concepts
            while len(current) > group_size:
                reduced_groups: list[ConsolidateResult] = []
                for start in range(0, len(current), group_size):
                    reduced_groups.append(reduce_group(current[start : start + group_size], []))
                reduce_levels += 1
                current = [
                    concept
                    for group in reduced_groups
                    for concept in _concepts_from_consolidated(group)
                ]
            consolidated = reduce_group(current, [])
            if reduce_levels == 0 and raw_concepts:
                reduce_levels = 1
        log_phase(
            "intradoc",
            "map_reduce_complete",
            (time.perf_counter() - pipeline_start) * 1000,
            intradoc_chunks=len(chunks),
            intradoc_map_batches=(len(map_inputs) + concurrency - 1) // concurrency,
            intradoc_map_calls=map_calls,
            intradoc_reduce_calls=reduce_calls,
            intradoc_reduce_levels=reduce_levels,
            intradoc_map_ms=round(map_ms, 2),
            intradoc_reduce_ms=round(reduce_ms, 2),
        )
        return {
            "doc_description": consolidated.doc_description,
            "doc_type": consolidated.doc_type,
            "concepts": _concepts_from_consolidated(consolidated),
            "passages": [{"passage_index": i, "text": chunk} for i, chunk in enumerate(chunks)],
        }

    return RunnableLambda(_intradoc)


def _live_intradoc_revise() -> Runnable:
    """Worker LLM: structured intradoc node title + description revision."""
    from app.llm.schemas.intradoc import IntradocRevisePayload

    prompt = ChatPromptTemplate.from_messages(
        [
            ("system", load_prompt("intradoc_revise", project_scope="{project_scope}")),
            (
                "human",
                (
                    "Node kind: {node_kind}\nCurrent title: {old_title}\n"
                    "Current description:\n{old_description}\n\n"
                    "User revision request:\n{user_request}"
                ),
            ),
        ]
    )
    return prompt | structured_llm(IntradocRevisePayload, caller="Intradoc.revise", max_tokens=768)


@dataclass
class AgentChains:
    """Bundle of LangChain runnables invoked by workers and ingest."""

    supervisor: Runnable
    conversation: Runnable
    gist_summarize: Runnable
    gist_finalize: Runnable
    gist_revise: Runnable
    project_scope: Runnable
    retrieval_summary: Runnable
    intradoc: Runnable
    intradoc_revise: Runnable
    document_structure: Runnable


def get_chains() -> AgentChains:
    """Live vLLM runnables for workers and ingest."""
    return AgentChains(
        supervisor=_live_supervisor(),
        conversation=_live_conversation(),
        gist_summarize=_live_gist_summarize(),
        gist_finalize=_live_gist_finalize(),
        gist_revise=_live_gist_revise(),
        project_scope=_live_scope(),
        retrieval_summary=_live_retrieval_summary(),
        intradoc=_live_intradoc(),
        intradoc_revise=_live_intradoc_revise(),
        document_structure=_live_document_structure(),
    )
