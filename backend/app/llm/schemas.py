"""Pydantic outputs for LangChain structured LLM steps (guided JSON schemas)."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

# Dock worker kinds the Supervisor may dispatch (specialist + conversation + control).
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

# Fine-grained action within a worker (ingest, graph edit, scope, jobs, chat).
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

# How project_scope worker should merge proposed introduction text.
ScopeRevisionMode = Literal["incremental", "replace"]

# job_control actions on an existing or pending dock job.
JobAction = Literal["pause", "resume", "cancel", "delete", "run"]


class DispatchTask(BaseModel):
    """One executable action inside a multi-action Supervisor plan (``dispatch_tasks`` row)."""

    worker: WorkerName = Field(
        description="Specialist or conversation worker that should run this action.",
    )
    intent: WorkerIntent = Field(
        description=("Specific task within the worker (e.g. source_summary, link, job_control)."),
    )
    dispatch: bool = Field(
        default=True,
        description=("Whether this task should create or run a dock job (false = plan-only row)."),
    )
    reply: str | None = Field(
        default=None,
        description=(
            "Short user-visible text for conversation-only rows; null when dispatching work."
        ),
    )
    source_field: str | None = Field(
        default=None,
        description=(
            "Exact ``custom_fields`` key holding the source for this task, "
            "when the user picked a field."
        ),
    )
    source_reference: str | None = Field(
        default=None,
        description=("Exact URL or arXiv id from the user for this task; must not be invented."),
    )
    source_error: str | None = Field(
        default=None,
        description="Reserved for downstream validation; Supervisor should leave null.",
    )
    title: str | None = Field(
        default=None,
        description=(
            "Scratch or graph object title when the intent requires "
            "an explicit title from the user."
        ),
    )
    content: str | None = Field(
        default=None,
        description="Note/todo/gist body or other content the user supplied for this task.",
    )
    target_id: str | None = Field(
        default=None,
        description=(
            "Single node id (reorg hub, todo to promote, etc.) or "
            "``job_id`` for job_control/status."
        ),
    )
    job_action: JobAction | None = Field(
        default=None,
        description=(
            "Pause/resume/cancel/delete/run on ``target_id`` when ``intent=job_control``."
        ),
    )
    root_id: str | None = Field(
        default=None,
        description=("Source ROOT node id for link placement or gist update on an existing paper."),
    )
    target_ids: list[str] | None = Field(
        default=None,
        description=(
            "Destination graph node ids for link/unlink intents; ids must come from turn context."
        ),
    )
    defer: bool = Field(
        default=False,
        description=(
            "If true, enqueue as pending until predecessors complete or the user runs the job."
        ),
    )
    after_job_ids: list[str] | None = Field(
        default=None,
        description=(
            "This task may start only after these open ``job_id`` values reach a terminal state."
        ),
    )
    after_affinity_keys: list[str] | None = Field(
        default=None,
        description=(
            "Resolve blockers by worker name or dock affinity key "
            "(e.g. gist on a source) when job ids are unknown."
        ),
    )


class WorkerRoute(BaseModel):
    """Supervisor routing decision for one dock turn (top-level plan plus optional ``dispatch_tasks``)."""

    worker: WorkerName = Field(
        description=(
            "Primary worker for a single-action turn; use conversation when "
            "``multi_action`` with a task list."
        ),
    )
    intent: WorkerIntent = Field(
        description=(
            "Primary intent for a single-action turn; each ``dispatch_tasks`` row "
            "has its own intent when multi-action."
        ),
    )
    dispatch: bool = Field(
        description=(
            "True when the top-level worker should run this turn; false for "
            "conversation-only or plan-only multi-action."
        ),
    )
    reply: str | None = Field(
        default=None,
        description=(
            "User-facing chat text when ``worker=conversation`` and no specialist dispatch; "
            "null when jobs are planned."
        ),
    )
    source_field: str | None = Field(
        default=None,
        description=(
            "``custom_fields`` key for the selected source on a single-action gist/intradoc route."
        ),
    )
    source_reference: str | None = Field(
        default=None,
        description=(
            "Selected URL or arXiv id on a single-action ingest route; null when using "
            "``source_field`` or ``dispatch_tasks``."
        ),
    )
    source_error: str | None = Field(
        default=None,
        description=(
            "Set by Python validation after the LLM (e.g. unreadable source); "
            "Supervisor returns null."
        ),
    )
    title: str | None = Field(
        default=None,
        description=(
            "Scratch/graph title when a single-action intent needs "
            "explicit user-provided title text."
        ),
    )
    content: str | None = Field(
        default=None,
        description=(
            "User-provided body text for scratch, gist commit, or similar single-action intents."
        ),
    )
    target_id: str | None = Field(
        default=None,
        description=(
            "Single node or job id for reorg, scratch promote, job_control, "
            "or status on a single-action route."
        ),
    )
    job_action: JobAction | None = Field(
        default=None,
        description="Job control verb when ``intent=job_control`` on the top-level route.",
    )
    root_id: str | None = Field(
        default=None,
        description="ROOT id for link or gist-update on a single-action route.",
    )
    target_ids: list[str] | None = Field(
        default=None,
        description=(
            "Link destination ids on a single-action route; must match resolved turn context ids."
        ),
    )
    dispatch_tasks: list[DispatchTask] = Field(
        default_factory=list,
        description=(
            "Ordered list of actions when the user requested two or more things in one turn."
        ),
    )
    fan_out_same_worker: bool = Field(
        default=False,
        description=(
            "Expand one worker/intent across every URL-bearing ``custom_fields`` key "
            "without listing each row manually."
        ),
    )
    multi_action: bool = Field(
        default=False,
        description=(
            "True when the turn combines multiple sources, jobs, or chained specialist work."
        ),
    )
    defer: bool = Field(
        default=False,
        description=(
            "Defer the top-level job until ``after_job_ids`` / ``after_affinity_keys`` allow start."
        ),
    )
    after_job_ids: list[str] | None = Field(
        default=None,
        description="Top-level DAG predecessors by concrete open ``job_id``.",
    )
    after_affinity_keys: list[str] | None = Field(
        default=None,
        description=(
            "Top-level DAG predecessors resolved via worker/affinity keys "
            "when job ids are not named."
        ),
    )
    needs_reference_resolution: bool = Field(
        default=False,
        description=(
            "Recorded on the supervisor pass when graph reference binding was incomplete; "
            "usually false from the LLM."
        ),
    )
    unresolved_names: list[str] = Field(
        default_factory=list,
        description=(
            "Graph names the user named that could not be bound; optional echo for clarify flows."
        ),
    )


class ReferenceMention(BaseModel):
    """One mention the reference structurer aligned to the resolution menu (or no match)."""

    mention: str = Field(
        default="",
        description="Substring or phrase from the utterance that referred to a graph entity.",
    )
    proxy: int = Field(
        default=-1,
        description=(
            "1-based index into the closed resolution menu for this turn, "
            "or -1 when no menu row matches."
        ),
    )
    kind: Literal["name", "deixis", "symbol"] | None = Field(
        default=None,
        description=(
            "Whether the mention is a proper name, deictic reference, "
            "or project symbol (e.g. Genesis)."
        ),
    )


class ReferenceResolutionResult(BaseModel):
    """Structured output from the reference-resolution LLM (proxy picks over a fixed id menu)."""

    references: list[ReferenceMention] = Field(
        default_factory=list,
        description="All references extracted from the utterance with menu proxy indices.",
    )


class ProjectScopeResult(BaseModel):
    """Proposed project introduction after the project_scope worker LLM pass."""

    revision_mode: ScopeRevisionMode = Field(
        description="``incremental`` merges edits into existing intro; ``replace`` overwrites it.",
    )
    proposed_introduction: str = Field(
        description=(
            "Full proposed project scope / introduction text for the user to approve or save."
        ),
    )


class PassageConcept(BaseModel):
    """Single concept candidate extracted from one intradoc map-step passage chunk."""

    idx: int = Field(
        description=(
            "Stable index of this concept within the passage extract (map-step local id)."
        ),
    )
    title: str = Field(
        description="Short concept label suitable for graph display.",
    )
    description: str = Field(
        description="One or two sentences describing the concept in passage context.",
    )


class PassageExtractResult(BaseModel):
    """Map-step LLM output: concepts from one intra-document text passage."""

    concepts: list[PassageConcept] = Field(
        default_factory=list,
        description="Concepts proposed from this passage before global merge.",
    )


class CanonicalConcept(BaseModel):
    """Deduped concept after intradoc reduce with provenance back to passages."""

    title: str = Field(
        description="Merged canonical concept title.",
    )
    description: str = Field(
        description="Merged canonical description across overlapping passage mentions.",
    )
    passage_indices: list[int] = Field(
        default_factory=list,
        description=("Map-step passage indexes that contributed evidence for this concept."),
    )


class ConsolidateResult(BaseModel):
    """Reduce-step LLM output: document-level metadata plus merged concept list."""

    doc_description: str = Field(
        default="",
        description="Short summary of the document as a whole.",
    )
    doc_type: str = Field(
        default="paper",
        description="Coarse document category (e.g. paper, notes) for ingest metadata.",
    )
    concepts: list[CanonicalConcept] = Field(
        default_factory=list,
        description="Final deduplicated concepts to materialize on the intradoc graph.",
    )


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
    """Materialized document span with character offsets and gist/intradoc inclusion flags."""

    id: str = Field(
        description="Outline section id (matches structure cache / selection ids).",
    )
    title: str = Field(
        description="Section heading text from the outline.",
    )
    start_char: int = Field(
        description="Inclusive start offset in the normalized source text.",
    )
    end_char: int = Field(
        description="Exclusive end offset in the normalized source text.",
    )
    role: str = Field(
        default="other",
        description="Semantic section role string (may mirror ``DocumentSectionRole``).",
    )
    include_for_gist: bool = Field(
        default=True,
        description="Whether this span is eligible for gist summarization.",
    )
    include_for_intradoc: bool = Field(
        default=True,
        description="Whether this span is eligible for intradoc concept extraction.",
    )


class SectionRoleEntry(BaseModel):
    """Semantic role label assigned to one outline candidate id before span materialization."""

    id: str = Field(
        description="Outline section id receiving a role label.",
    )
    role: DocumentSectionRole = Field(
        default="other",
        description=("Abstract, introduction, body, conclusion, references, appendix, or other."),
    )


class DocumentSectionSelection(BaseModel):
    """LLM-chosen subset of outline sections plus roles before building ``DocumentSection`` spans."""

    selected_section_ids: list[str] = Field(
        default_factory=list,
        description="Outline ids to include in structure materialization for this ingest pass.",
    )
    section_roles: list[SectionRoleEntry] = Field(
        default_factory=list,
        description="Per-id semantic roles aligned with ``selected_section_ids``.",
    )


class DocumentStructureResult(BaseModel):
    """Validated section list persisted in the document structure cache."""

    sections: list[DocumentSection] = Field(
        default_factory=list,
        description="Fully materialized sections with offsets and inclusion flags.",
    )


class IntradocManifestConcept(BaseModel):
    """Manifest v2 row: stable concept id, title, and backing outline section ids."""

    concept_id: str = Field(
        description="Stable id for this concept across manifest and hydrate steps.",
    )
    title: str = Field(
        description="Short concept title for the manifest outline.",
    )
    section_ids: list[str] = Field(
        default_factory=list,
        description="Outline section ids whose text supports this concept.",
    )


class IntradocManifestResult(BaseModel):
    """Manifest v2 LLM step: document summary and concept outline keyed to sections."""

    doc_description: str = Field(
        default="",
        description="Document-level blurb produced at manifest time.",
    )
    doc_type: str = Field(
        default="paper",
        description="Coarse document category for intradoc metadata.",
    )
    concepts: list[IntradocManifestConcept] = Field(
        default_factory=list,
        description="Concept stubs to hydrate in a second LLM pass.",
    )


class IntradocHydrateResult(BaseModel):
    """Hydrate v2 LLM step: full title and description for one manifest concept id."""

    concept_id: str = Field(
        description="Must match the ``concept_id`` from the manifest row being hydrated.",
    )
    title: str = Field(
        description="Refined concept title after reading linked section text.",
    )
    description: str = Field(
        description="Full concept description after reading linked section text.",
    )
