"""Structured outputs for non-supervisor LLM chains (ingest, intradoc, references)."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

from app.llm.schemas.workers import ScopeRevisionMode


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
