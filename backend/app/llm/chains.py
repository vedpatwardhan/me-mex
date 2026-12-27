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
    IntradocHydrateResult,
    IntradocManifestResult,
    PassageExtractResult,
    ProjectScopeResult,
)
from app.prompts import load_prompt
from app.services.phase_timing import log_phase


def _concepts_from_consolidated(
    consolidated: ConsolidateResult,
) -> list[dict[str, Any]]:
    """Assign staging-style concept ids from reduce output."""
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
                load_prompt("passage_concept_extraction", doc_title="{doc_title}"),
            ),
            ("human", "{chunk_payload}"),
        ]
    )
    map_chain = map_prompt | structured_llm(
        PassageExtractResult,
        caller="IntraDoc.map",
        max_tokens=settings.LLM_COMPLETION_MAX_TOKENS,
    )

    reduce_prompt = ChatPromptTemplate.from_messages(
        [
            ("system", load_prompt("consolidate_concepts", doc_title="{doc_title}")),
            ("human", "{reduce_payload}"),
        ]
    )
    reduce_chain = reduce_prompt | structured_llm(
        ConsolidateResult,
        caller="IntraDoc.reduce",
        max_tokens=settings.CONSOLIDATION_MAX_TOKENS,
        max_retries=1,
    )

    def _intradoc(inputs: dict[str, Any]) -> dict[str, Any]:
        """Split text, batch map extractions, hierarchical reduce, emit staging dict."""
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


def _live_intradoc_manifest_v2() -> Runnable:
    """Ingest LLM: manifest concept outline then per-concept hydrate."""
    manifest_prompt = ChatPromptTemplate.from_messages(
        [
            ("system", load_prompt("intradoc_manifest", doc_title="{doc_title}")),
            ("human", "{manifest_payload}"),
        ]
    )
    manifest_chain = manifest_prompt | structured_llm(
        IntradocManifestResult,
        caller="IntraDoc.manifest",
        max_tokens=1024,
    )
    hydrate_prompt = ChatPromptTemplate.from_messages(
        [
            ("system", load_prompt("intradoc_hydrate", doc_title="{doc_title}")),
            ("human", "{hydrate_payload}"),
        ]
    )
    hydrate_chain = hydrate_prompt | structured_llm(
        IntradocHydrateResult,
        caller="IntraDoc.hydrate",
        max_tokens=settings.LLM_COMPLETION_MAX_TOKENS,
    )

    def _section_text(
        text: str, section_ids: list[str], structure_sections: list[dict[str, Any]]
    ) -> str:
        """Concatenate source spans for manifest concept section ids."""
        by_id = {str(s.get("id")): s for s in structure_sections}
        parts: list[str] = []
        for sid in section_ids:
            section = by_id.get(sid)
            if not section:
                continue
            start = int(section.get("start_char") or 0)
            end = int(section.get("end_char") or len(text))
            parts.append(text[start:end].strip())
        return "\n\n".join(p for p in parts if p)

    def _intradoc_v2(inputs: dict[str, Any]) -> dict[str, Any]:
        """Manifest invoke, parallel hydrates, return staging-shaped concept/passage dict."""
        pipeline_start = time.perf_counter()
        text = (inputs.get("text") or "").strip()
        doc_title = inputs.get("doc_title") or "Document"
        user_intent = inputs.get("user_intent") or ""
        checkpoint = inputs.get("checkpoint")
        structure_sections: list[dict[str, Any]] = list(inputs.get("structure_sections") or [])
        if callable(checkpoint):
            checkpoint()
        section_summaries = [
            {
                "id": s.get("id"),
                "title": s.get("title"),
                "preview": text[int(s.get("start_char", 0)) : int(s.get("start_char", 0)) + 120],
            }
            for s in structure_sections
            if s.get("include_for_intradoc", True)
        ]
        manifest_payload = json.dumps(
            {
                "user_intent": user_intent,
                "section_summaries": section_summaries,
                "gist_text": (inputs.get("gist_text") or "")[:1500],
            },
            ensure_ascii=False,
        )
        manifest: IntradocManifestResult = manifest_chain.invoke(
            {"doc_title": doc_title, "manifest_payload": manifest_payload}
        )
        sibling_titles = [c.title for c in manifest.concepts]
        hydrate_inputs = []
        for concept in manifest.concepts:
            section_text = (
                _section_text(text, concept.section_ids, structure_sections)
                or text[: passage_chunk_size_chars()]
            )
            hydrate_inputs.append(
                {
                    "doc_title": doc_title,
                    "hydrate_payload": json.dumps(
                        {
                            "user_intent": user_intent,
                            "concept_id": concept.concept_id,
                            "concept_title": concept.title,
                            "sibling_titles": [t for t in sibling_titles if t != concept.title],
                            "section_text": section_text,
                        },
                        ensure_ascii=False,
                    ),
                }
            )
        concurrency = max(1, settings.INGEST_EXTRACTION_CONCURRENCY)
        hydrated: list[IntradocHydrateResult] = []
        for start in range(0, len(hydrate_inputs), concurrency):
            if callable(checkpoint):
                checkpoint()
            batch = hydrate_inputs[start : start + concurrency]
            hydrated.extend(hydrate_chain.batch(batch, config={"max_concurrency": concurrency}))
        concepts = [
            {
                "concept_id": row.concept_id,
                "title": row.title,
                "description": row.description,
                "passage_indices": [0],
            }
            for row in hydrated
        ]
        if structure_sections:
            passages = [
                {
                    "passage_index": i,
                    "text": text[int(s.get("start_char", 0)) : int(s.get("end_char", len(text)))],
                }
                for i, s in enumerate(structure_sections)
                if s.get("include_for_intradoc", True)
            ]
        else:
            splitter = RecursiveCharacterTextSplitter(
                chunk_size=passage_chunk_size_chars(),
                chunk_overlap=0,
            )
            chunks = splitter.split_text(text) if text else [""]
            passages = [{"passage_index": i, "text": chunk} for i, chunk in enumerate(chunks)]
        log_phase(
            "intradoc",
            "manifest_v2_complete",
            (time.perf_counter() - pipeline_start) * 1000,
            manifest_concepts=len(manifest.concepts),
            hydrate_calls=len(hydrate_inputs),
        )
        return {
            "doc_description": manifest.doc_description,
            "doc_type": manifest.doc_type,
            "concepts": concepts,
            "passages": passages,
        }

    return RunnableLambda(_intradoc_v2)


def _select_intradoc_chain() -> Runnable:
    """Choose map-reduce or manifest_v2 intradoc runnable from settings."""
    if settings.INTRADOC_PIPELINE == "manifest_v2":
        return _live_intradoc_manifest_v2()
    return _live_intradoc()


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
        intradoc=_select_intradoc_chain(),
        document_structure=_live_document_structure(),
    )
