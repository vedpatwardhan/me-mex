"""Deterministic LLM/scorer doubles for unit tests only — never import from ``app/``."""

from __future__ import annotations

import json
import re
import uuid
from typing import Any

from app.agents.routing.reference_resolution import NO_MATCH_PROXY, ResolutionMenuRow
from app.agents.routing.source_reference import resolve_source_reference
from app.llm.budget import passage_chunk_size_chars
from app.llm.chains import AgentChains, _concepts_from_consolidated
from app.llm.schemas import (
    CanonicalConcept,
    ConsolidateResult,
    DocumentSectionSelection,
    PassageConcept,
    PassageExtractResult,
    ProjectScopeResult,
    ReferenceMention,
    ReferenceResolutionResult,
    RouteTask,
    SectionRoleEntry,
    SupervisorPlan,
    WorkerRoute,
)
from app.models import Project
from app.services.decision_scorer import DecisionScorerProtocol, MockDecisionScorer
from langchain_core.runnables import RunnableLambda
from langchain_text_splitters import RecursiveCharacterTextSplitter

_recorded_intradoc: list[dict[str, str]] | None = None

_DEIXIS_RE = re.compile(
    r"\b(it|this|that|the one we approved|the paper|this paper|that paper)\b",
    re.IGNORECASE,
)


def set_recorded_intradoc_for_tests(rows: list[dict[str, str]] | None) -> None:
    """Optional fixture rows for stub ``intradoc`` chain in tests."""
    global _recorded_intradoc
    _recorded_intradoc = rows


def mock_decision_scorer() -> DecisionScorerProtocol:
    return MockDecisionScorer()


def structure_references_heuristic(
    utterance: str,
    menu: list[ResolutionMenuRow],
    *,
    ledger_by_name: dict[str, str],
    routing_hints: dict[str, Any],
) -> ReferenceResolutionResult:
    """Test-only structurer double (not used in production ``app/``)."""
    del routing_hints
    text = (utterance or "").strip()
    lower = text.lower()
    refs: list[ReferenceMention] = []
    used_proxies: set[int] = set()

    for name, node_id in ledger_by_name.items():
        if name.lower() in lower:
            proxy = next((r.proxy for r in menu if r.node_id == node_id), NO_MATCH_PROXY)
            if proxy not in used_proxies and proxy != NO_MATCH_PROXY:
                refs.append(ReferenceMention(mention=name, proxy=proxy, kind="name"))
                used_proxies.add(proxy)

    for row in menu:
        if row.title and row.title.lower() in lower and row.proxy not in used_proxies:
            refs.append(ReferenceMention(mention=row.title, proxy=row.proxy, kind="name"))
            used_proxies.add(row.proxy)

    if re.search(r"\bgenesis\b", lower, re.IGNORECASE):
        row = next((r for r in menu if "genesis" in r.tags), None)
        if row and row.proxy not in used_proxies:
            refs.append(ReferenceMention(mention="Genesis", proxy=row.proxy, kind="symbol"))
            used_proxies.add(row.proxy)

    if _DEIXIS_RE.search(text):
        current_rows = [r for r in menu if "current_source" in r.tags]
        if len(current_rows) == 1 and current_rows[0].proxy not in used_proxies:
            refs.append(ReferenceMention(mention="it", proxy=current_rows[0].proxy, kind="deixis"))
            used_proxies.add(current_rows[0].proxy)
        else:
            refs.append(ReferenceMention(mention="it", proxy=NO_MATCH_PROXY, kind="deixis"))

    return ReferenceResolutionResult(references=refs)


def _worker_route_to_plan(route: WorkerRoute) -> SupervisorPlan:
    return SupervisorPlan(
        reply=route.reply,
        tasks=[RouteTask.model_validate(route.model_dump())],
        source_error=route.source_error,
    )


def _keyword_worker_route(text: str, context: dict, project: Project) -> WorkerRoute:
    """Inner stub route as a single ``WorkerRoute`` row."""
    t = text.lower()
    fields = context.get("custom_fields") or {}
    source = resolve_source_reference(text, fields)
    source_field = source.field_name or ("raw_text" if fields.get("raw_text") else None)
    if any(
        phrase in t
        for phrase in ("deep read", "intra-doc", "staging", "detailed", "in detail", "analysis")
    ):
        return WorkerRoute(
            worker="intradoc",
            intent="create_intradoc",
            dispatch=True,
            source_field=source_field,
            source_reference=source.url,
        )
    if source.url and any(
        phrase in t
        for phrase in (
            "gist",
            "summary",
            "summarize",
            "summarise",
            "overview",
            "what is this paper about",
        )
    ):
        return WorkerRoute(
            worker="gist",
            intent="create_gist",
            dispatch=True,
            source_field=source.field_name,
            source_reference=source.url,
        )
    if any(phrase in t for phrase in ("create root", "save gist", "commit gist")):
        return WorkerRoute(
            worker="gist",
            intent="create_gist",
            dispatch=True,
            source_field=source_field,
            source_reference=source.url,
            title=fields.get("title"),
            content=fields.get("gist"),
        )
    if "create note" in t or "add note" in t:
        return WorkerRoute(
            worker="reorg",
            intent="create_mutable",
            dispatch=True,
            title=fields.get("title")
            or (text.split(":", 1)[-1].strip() if ":" in text else "Note"),
            content=fields.get("body"),
        )
    if "create todo" in t or "add todo" in t:
        return WorkerRoute(
            worker="reorg",
            intent="create_mutable",
            dispatch=True,
            title=fields.get("title")
            or (text.split(":", 1)[-1].strip() if ":" in text else "ToDo"),
            content=fields.get("body"),
        )
    if "promote todo" in t or fields.get("promote_todo_id"):
        return WorkerRoute(
            worker="reorg",
            intent="update_mutable",
            dispatch=True,
            target_id=fields.get("promote_todo_id"),
        )
    if "where does" in t or "connect" in t or "place" in t:
        return WorkerRoute(worker="link", intent="create_link", dispatch=True)
    if "reorg" in t or "split" in t:
        return WorkerRoute(
            worker="reorg",
            intent="propose_reorg",
            dispatch=True,
            target_id="hub_stub_crowded",
        )
    if "what relates" in t or "retrieval" in t or "highlight" in t:
        return WorkerRoute(worker="retrieval", intent="query_related", dispatch=True)
    if any(phrase in t for phrase in ("pause", "resume", "abort", "delete job", "remove job")):
        jobs = (context.get("session_state") or {}).get("active_jobs") or []
        job_id = str(jobs[0]["job_id"]) if len(jobs) == 1 else None
        if "pause" in t or "hold" in t or "suspend" in t:
            intent = "pause_job"
        elif "resume" in t or "unpause" in t:
            intent = "resume_job"
        elif "delete" in t or "remove" in t:
            intent = "delete_job"
        else:
            intent = "cancel_job"
        return WorkerRoute(
            worker="job_control",
            intent=intent,
            dispatch=True,
            target_id=job_id,
        )
    if "cancel" in t and "status" not in t:
        jobs = (context.get("session_state") or {}).get("active_jobs") or []
        job_id = str(jobs[0]["job_id"]) if len(jobs) == 1 else None
        return WorkerRoute(
            worker="job_control",
            intent="cancel_job",
            dispatch=True,
            target_id=job_id,
        )
    if any(word in t for word in ("status", "progress", "status check", "still running")):
        return WorkerRoute(worker="job_control", intent="job_status", dispatch=False)
    if "approve" in t or "dismiss" in t:
        return WorkerRoute(worker="conversation", intent="conversation", dispatch=False)
    if "save scope" in t or "update_project_scope" in t:
        return WorkerRoute(
            worker="project_scope",
            intent="save_scope",
            dispatch=True,
            content=text.split(":", 1)[-1].strip() if ":" in text else None,
        )
    if not (project.introduction or "").strip() and (
        "scope" in t or "introduction" in t or t.strip() in ("hello", "hi")
    ):
        return WorkerRoute(worker="project_scope", intent="save_scope", dispatch=False)
    if not (project.introduction or "").strip() and len(text.strip()) >= 30:
        return WorkerRoute(worker="project_scope", intent="save_scope", dispatch=True)
    return WorkerRoute(worker="conversation", intent="conversation", dispatch=False)


def keyword_route(text: str, context: dict, project: Project) -> SupervisorPlan:
    """Test-only keyword supervisor double — forbidden on ``@pytest.mark.llm`` tests."""
    return _worker_route_to_plan(_keyword_worker_route(text, context, project))


def _intradoc_from_recorded(text: str) -> dict[str, Any] | None:
    if not _recorded_intradoc:
        return None
    splitter = RecursiveCharacterTextSplitter(
        chunk_size=passage_chunk_size_chars(),
        chunk_overlap=0,
    )
    chunks = splitter.split_text(text.strip()) if text.strip() else [""]
    concepts = [
        {
            "concept_id": f"c{i + 1}_{uuid.uuid4().hex[:6]}",
            "title": r["title"],
            "description": r.get("description", ""),
            "passage_indices": r.get("passage_indices") or list(range(len(chunks))),
        }
        for i, r in enumerate(_recorded_intradoc)
    ]
    return {
        "doc_description": "Recorded document summary.",
        "doc_type": "paper",
        "concepts": concepts,
        "passages": [{"passage_index": i, "text": chunk} for i, chunk in enumerate(chunks)],
    }


def stub_agent_chains() -> AgentChains:
    """Bundle of deterministic runnables for monkeypatching ``get_chains`` in unit tests."""

    def _stub_supervisor_run(inp: dict) -> SupervisorPlan:
        intro = inp.get("introduction")
        if intro is None:
            intro = inp.get("project_scope") or ""
            if intro == "(empty)":
                intro = ""
        project = Project(_id="p", name="p", introduction=intro)
        return keyword_route(inp["text"], inp.get("context") or {}, project)

    def _stub_conversation_run(inp: dict) -> str:
        scope = (inp.get("project_scope") or "").strip()
        prefix = f"[stub] Project scope: {scope[:120]}… " if scope else "[stub] "
        return f"{prefix}You said: {inp['text'][:400]}"

    def _stub_gist_finalize_run(inp: dict) -> Any:
        from app.llm.schemas.gist import GistRootPayload

        draft = str(inp.get("draft_summary") or "").strip()
        hint = str(inp.get("title_hint") or inp.get("source_title") or "Untitled").strip()
        return GistRootPayload(title=hint or "Untitled", gist=draft[:2000] or "Stub gist.")

    def _stub_gist_revise_run(inp: dict) -> Any:
        from app.llm.schemas.gist import GistRootPayload

        title = str(inp.get("old_title") or "Untitled")
        gist = str(inp.get("old_gist") or "")
        req = str(inp.get("user_request") or "")
        if "Updated gist text." in req:
            gist = "Updated gist text."
        return GistRootPayload(title=title, gist=gist)

    def _stub_scope_run(inp: dict) -> ProjectScopeResult:
        payload = inp.get("payload") or "{}"
        try:
            parsed = json.loads(payload)
        except (TypeError, json.JSONDecodeError):
            parsed = {}
        baseline = str(parsed.get("baseline_proposal") or "").strip()
        latest = str(parsed.get("latest_user_message") or "").strip()
        force_replace = bool(parsed.get("force_scope_rewrite"))
        revision_mode = "replace" if force_replace or not baseline else "incremental"
        proposed = latest if revision_mode == "replace" else f"{baseline}\n\n{latest}"
        return ProjectScopeResult(
            revision_mode=revision_mode,
            proposed_introduction=proposed.strip(),
        )

    def _stub_retrieval_run(inp: dict) -> str:
        ids = inp.get("highlighted_ids") or []
        return f"[stub] Highlighted {len(ids)} related nodes for: {inp.get('query', '')[:120]}"

    def _stub_intradoc_revise_run(inp: dict) -> Any:
        from app.llm.schemas.intradoc import IntradocRevisePayload

        title = str(inp.get("old_title") or "Untitled")
        description = str(inp.get("old_description") or "")
        req = str(inp.get("user_request") or "")
        if "Updated concept body." in req:
            description = "Updated concept body."
        return IntradocRevisePayload(title=title, description=description)

    def _stub_intradoc_run(inp: dict) -> dict[str, Any]:
        text = (inp.get("text") or "").strip()
        recorded = _intradoc_from_recorded(text)
        if recorded is not None:
            return recorded
        splitter = RecursiveCharacterTextSplitter(
            chunk_size=passage_chunk_size_chars(),
            chunk_overlap=0,
        )
        chunks = splitter.split_text(text) if text else [""]
        raw: list[PassageExtractResult] = []
        for i, chunk in enumerate(chunks):
            snippet = re.sub(r"\s+", " ", chunk.strip())[:80]
            raw.append(
                PassageExtractResult(
                    concepts=[
                        PassageConcept(
                            idx=0,
                            title=snippet or f"Passage {i + 1}",
                            description="Stub extract.",
                        )
                    ]
                )
            )
        consolidated = ConsolidateResult(
            doc_description="Stub",
            concepts=[
                CanonicalConcept(
                    title=c.concepts[0].title,
                    description=c.concepts[0].description,
                    passage_indices=[i],
                )
                for i, c in enumerate(raw)
            ],
        )
        return {
            "doc_description": consolidated.doc_description,
            "doc_type": consolidated.doc_type,
            "concepts": _concepts_from_consolidated(consolidated),
            "passages": [{"passage_index": i, "text": chunk} for i, chunk in enumerate(chunks)],
        }

    def _stub_document_structure_run(payload: dict[str, Any]) -> DocumentSectionSelection:
        purpose = str(payload.get("purpose") or "")
        max_sections = int(payload.get("max_sections") or 0)
        outline_raw = payload.get("outline_json") or "{}"
        try:
            outline_payload = (
                json.loads(outline_raw) if isinstance(outline_raw, str) else outline_raw
            )
        except json.JSONDecodeError:
            outline_payload = {}
        outline = outline_payload.get("outline") if isinstance(outline_payload, dict) else []
        if outline:
            ids = [str(row.get("id")) for row in outline if row.get("id")]
        else:
            candidates = payload.get("candidates") or []
            ids = [str(row.get("id")) for row in candidates if row.get("id")]
        if not ids:
            ids = ["c0"]
        if purpose == "gist" and max_sections > 0:
            ids = ids[:max_sections]
        return DocumentSectionSelection(
            selected_section_ids=ids,
            section_roles=[SectionRoleEntry(id=cid, role="other") for cid in ids],
        )

    return AgentChains(
        supervisor=RunnableLambda(_stub_supervisor_run),
        conversation=RunnableLambda(_stub_conversation_run),
        gist_summarize=RunnableLambda(lambda inp: (inp.get("text") or "")[:400]),
        gist_finalize=RunnableLambda(_stub_gist_finalize_run),
        gist_revise=RunnableLambda(_stub_gist_revise_run),
        project_scope=RunnableLambda(_stub_scope_run),
        retrieval_summary=RunnableLambda(_stub_retrieval_run),
        intradoc=RunnableLambda(_stub_intradoc_run),
        intradoc_revise=RunnableLambda(_stub_intradoc_revise_run),
        document_structure=RunnableLambda(_stub_document_structure_run),
    )
