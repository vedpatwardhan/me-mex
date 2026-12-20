"""Pydantic outputs for LangChain structured steps."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

WorkerName = Literal[
    "conversation",
    "gist",
    "intradoc",
    "link",
    "reorg",
    "retrieval",
    "scratch",
    "project_scope",
    "job_control",
]
WorkerIntent = Literal[
    "conversation",
    "source_summary",
    "source_analysis",
    "commit_gist",
    "update_gist",
    "delete_root",
    "create_note",
    "create_todo",
    "promote_todo",
    "update_note",
    "update_todo",
    "delete_note",
    "delete_todo",
    "scope_conversation",
    "scope_save",
    "link",
    "unlink",
    "update_link",
    "update_source_graph",
    "remove_concept",
    "reorg",
    "retrieval",
    "status",
    "job_control",
]
ScopeRevisionMode = Literal["incremental", "replace"]
JobAction = Literal["pause", "resume", "cancel", "delete", "run"]


class DispatchTask(BaseModel):
    """One action to execute in a multi-action turn (Supervisor-populated)."""

    worker: WorkerName
    intent: WorkerIntent
    dispatch: bool = True
    reply: str | None = None
    source_field: str | None = None
    source_reference: str | None = None
    source_error: str | None = None
    title: str | None = None
    content: str | None = None
    target_id: str | None = None
    job_action: JobAction | None = None
    root_id: str | None = None
    target_ids: list[str] | None = None
    defer: bool = False
    after_job_ids: list[str] | None = None
    after_affinity_keys: list[str] | None = None


class WorkerRoute(BaseModel):
    """Structured Supervisor routing decision for one user turn."""

    worker: WorkerName
    intent: WorkerIntent
    dispatch: bool
    reply: str | None = None
    source_field: str | None = None
    source_reference: str | None = None
    source_error: str | None = None
    title: str | None = None
    content: str | None = None
    target_id: str | None = None
    job_action: JobAction | None = None
    root_id: str | None = None
    target_ids: list[str] | None = None
    dispatch_tasks: list[DispatchTask] = Field(default_factory=list)
    fan_out_same_worker: bool = False
    multi_action: bool = False
    defer: bool = False
    after_job_ids: list[str] | None = None
    after_affinity_keys: list[str] | None = None
    needs_reference_resolution: bool = False
    unresolved_names: list[str] = Field(default_factory=list)


class ReferenceMention(BaseModel):
    """One resolved or unresolved graph reference from the user utterance."""

    mention: str = ""
    proxy: int = -1
    kind: Literal["name", "deixis", "symbol"] | None = None


class ReferenceResolutionResult(BaseModel):
    """Structured output from the reference structurer LLM."""

    references: list[ReferenceMention] = Field(default_factory=list)


class ProjectScopeResult(BaseModel):
    """Proposed project introduction after scope worker LLM pass."""

    revision_mode: ScopeRevisionMode
    proposed_introduction: str


class PassageConcept(BaseModel):
    """One concept extracted from a single passage chunk."""

    idx: int
    title: str
    description: str


class PassageExtractResult(BaseModel):
    """Map-step output: concepts from one intra-doc passage."""

    concepts: list[PassageConcept] = Field(default_factory=list)


class CanonicalConcept(BaseModel):
    """Merged concept with provenance passage indices."""

    title: str
    description: str
    passage_indices: list[int] = Field(default_factory=list)


class ConsolidateResult(BaseModel):
    """Reduce-step output: doc metadata and deduplicated concepts."""

    doc_description: str = ""
    doc_type: str = "paper"
    concepts: list[CanonicalConcept] = Field(default_factory=list)


DocumentSectionRole = Literal[
    "abstract",
    "introduction",
    "body",
    "conclusion",
    "references",
    "appendix",
    "other",
]


class DocumentSection(BaseModel):
    """Materialized span with gist/intradoc inclusion flags."""

    id: str
    title: str
    start_char: int
    end_char: int
    role: str = "other"
    include_for_gist: bool = True
    include_for_intradoc: bool = True


class SectionRoleEntry(BaseModel):
    """Semantic role label for one outline candidate id."""

    id: str
    role: DocumentSectionRole = "other"


class DocumentSectionSelection(BaseModel):
    """LLM-picked section ids and roles before span materialization."""

    selected_section_ids: list[str] = Field(default_factory=list)
    section_roles: list[SectionRoleEntry] = Field(default_factory=list)


class DocumentStructureResult(BaseModel):
    """Validated section list stored in structure cache."""

    sections: list[DocumentSection] = Field(default_factory=list)


class IntradocManifestConcept(BaseModel):
    """Manifest row: concept id, title, and backing section ids."""

    concept_id: str
    title: str
    section_ids: list[str] = Field(default_factory=list)


class IntradocManifestResult(BaseModel):
    """Manifest v2 step: doc summary and concept outline per section."""

    doc_description: str = ""
    doc_type: str = "paper"
    concepts: list[IntradocManifestConcept] = Field(default_factory=list)


class IntradocHydrateResult(BaseModel):
    """Hydrate v2 step: full title and description for one manifest concept."""

    concept_id: str
    title: str
    description: str
