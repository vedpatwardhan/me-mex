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
    WorkerRoute,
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
    """Assemble Supervisor system text from prompts, contract, and routing hints."""
    scope = inp.get("project_scope") or ""
    core = (
        load_prompt("worker_route_compact")
        + "\n\n"
        + load_prompt("worker_route_core", project_scope=scope)
    )
    try:
        payload = json.loads(inp.get("payload") or "{}")
    except json.JSONDecodeError:
        payload = {}
    contract = payload.get("planning_contract") or {}
    url_count = int(contract.get("url_field_count") or 0)
    routing_ctx = inp.get("context") or {}
    session = routing_ctx.get("session_state") or {}
    open_jobs = len(session.get("active_jobs") or []) + len(session.get("pending_jobs") or [])
    if (
        contract.get("multi_url_requires_dispatch_tasks")
        or url_count >= 2
        or open_jobs >= 1
        or "session_state" in routing_ctx
    ):
        core = core + "\n\n" + load_prompt("worker_route_multi")
    link_ids = contract.get("link_target_ids") or []
    if link_ids:
        core += "\n\n**Link destinations (copy ids exactly into link `target_ids`):** " + ", ".join(
            link_ids
        )
    required = contract.get("required_dispatch_task_count")
    if required:
        keys = contract.get("url_field_keys") or []
        key_hint = f" Fields: {', '.join(keys)}." if keys else ""
        core += (
            f"\n\n**Multi-source plan:** emit exactly {required} `dispatch_tasks` rows; "
            f"`reply` must be null.{key_hint}"
        )
    if contract.get("prefer_dispatch_tasks_for_source_and_link"):
        core += (
            "\n\n**Source + hub link:** When the user wants a summary or read of the attached "
            "source and also wants it linked to a named hub, use `dispatch_tasks` "
            "(gist/intradoc then deferred link with `after_affinity_keys`)—not conversation-only."
        )
    example = contract.get("example_dispatch_tasks")
    if example:
        core += (
            "\n\n**Required dispatch_tasks shape for source + hub (copy field names/urls; "
            "keep defer and after_affinity_keys):**\n" + _prompt_json_block(example)
        )
    three = contract.get("example_three_paper_dispatch_tasks")
    if three:
        core += (
            "\n\n**Three attached URLs — emit exactly these three dispatch_tasks rows "
            "(gist/gist/intradoc on paper1/paper2/paper3):**\n" + _prompt_json_block(three)
        )
    staging = contract.get("intradoc_staging_protocol")
    if staging:
        core += (
            "\n\n**Staging deep read:** `custom_fields` include `raw_text` + `root_id`. "
            "Route intradoc without URL `source_field` — follow:\n" + _prompt_json_block(staging)
        )
    if contract.get("scope_onboarding_required"):
        core += (
            "\n\n**Scope unset:** User goals in `text` require "
            "`worker=project_scope`, `intent=scope_conversation`, `dispatch=true`, "
            "`content` with draft scope, `reply=null` — not conversation-only."
        )
    if contract.get("job_control_target_id_required"):
        core += (
            "\n\n**Job control:** When `job_action` is set, `target_id` MUST be the "
            "`job_id` from `singular_active_job_ids` in this contract (or active_jobs)."
        )
    retrieval = contract.get("retrieval_protocol")
    if retrieval:
        core += (
            "\n\n**Graph retrieval:** UI set `custom_fields.query_node_id` — route:\n"
            + _prompt_json_block(retrieval)
        )
    hints = payload.get("routing_binding_hints") or {}
    pref_root = hints.get("preferred_link_root_id")
    if pref_root:
        core += (
            f"\n\n**Current paper ROOT for link (`root_id`):** `{pref_root}` "
            "(when the user says “it” / “this paper” and names a hub)."
        )
    singular = hints.get("singular_active_jobs") or []
    if singular:
        core += "\n\n**Single active jobs (job_control `target_id`):** " + ", ".join(
            f"{r.get('worker')}={r.get('job_id')}" for r in singular
        )
    return core


def _live_supervisor() -> Runnable:
    """Worker LLM: structured ``WorkerRoute`` for Supervisor classify."""
    from app.agents.routing.supervisor_routing_budget import supervisor_completion_floor

    def _run(inp: dict) -> WorkerRoute:
        """Invoke prompt + structured LLM with dynamic system prompt."""
        max_tokens = int(inp.get("supervisor_max_tokens") or supervisor_completion_floor())
        prompt = ChatPromptTemplate.from_messages(
            [
                ("system", _supervisor_system_prompt(inp)),
                ("human", "{payload}"),
            ]
        )
        chain = prompt | structured_llm(
            WorkerRoute,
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


def _live_gist_draft() -> Runnable:
    """Worker LLM: short ROOT gist draft from extracted source text."""
    prompt = ChatPromptTemplate.from_messages(
        [
            ("system", load_prompt("gist_draft", project_scope="{project_scope}")),
            (
                "human",
                (
                    "Summary stage: {summary_stage}\nSource title: {source_title}\n"
                    "Source URL: {source_url}\n\nExtracted source text:\n{text}"
                ),
            ),
        ]
    )
    return prompt | chat_llm(caller="Gist.draft", max_tokens=512)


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
    gist_draft: Runnable
    project_scope: Runnable
    retrieval_summary: Runnable
    intradoc: Runnable
    document_structure: Runnable


def get_chains() -> AgentChains:
    """Live vLLM runnables for workers and ingest."""
    return AgentChains(
        supervisor=_live_supervisor(),
        conversation=_live_conversation(),
        gist_draft=_live_gist_draft(),
        project_scope=_live_scope(),
        retrieval_summary=_live_retrieval_summary(),
        intradoc=_select_intradoc_chain(),
        document_structure=_live_document_structure(),
    )
