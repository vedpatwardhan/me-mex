"""document_structure: format-level candidates + LLM section selection + span materialization."""

from __future__ import annotations

import hashlib
import json
import logging
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Literal

from app.ingest import fetch_cache
from app.llm.schemas import (
    DocumentSection,
    DocumentSectionSelection,
    DocumentStructureResult,
    SectionRoleEntry,
)
from app.services.phase_timing import log_phase

_log = logging.getLogger(__name__)

StructurePurpose = Literal["gist", "intradoc"]

_PREVIEW_LEN = 100
_LABEL_LEN = 80
_STRUCTURE_SCHEMA_VERSION = 4
_OUTLINE_BODY_OMITTED = (
    "Body excerpts omitted; use the outline (id, level, title) and session context only."
)
_GIST_BODY_OMITTED = _OUTLINE_BODY_OMITTED


@dataclass(frozen=True)
class SectionCandidate:
    """Format-derived section boundary before LLM selection."""

    id: str
    start_char: int
    label: str
    preview: str
    level: int = 0


def max_sections_for_gist(candidate_count: int) -> int:
    """Cap on section ids the structure LLM may return for gist."""
    n = max(1, candidate_count)
    return max(4, min(12, 4 + n // 5))


def max_sections_for_intradoc(candidate_count: int) -> int:
    """Higher cap for intradoc deep-read section selection."""
    n = max(1, candidate_count)
    return max(6, min(18, 6 + n // 3))


def max_sections_for_purpose(purpose: StructurePurpose, candidate_count: int) -> int:
    """Dispatch section cap by ingest purpose (gist vs intradoc)."""
    if purpose == "gist":
        return max_sections_for_gist(candidate_count)
    if purpose == "intradoc":
        return max_sections_for_intradoc(candidate_count)
    return 0


def collect_atx_heading_lines(text: str) -> list[dict[str, int | str]]:
    """Format-level index: markdown ATX heading lines with start_char."""
    rows: list[dict[str, int | str]] = []
    offset = 0
    for line in text.splitlines(keepends=True):
        stripped = line.lstrip()
        if stripped.startswith("#"):
            level = 0
            for ch in stripped:
                if ch == "#":
                    level += 1
                else:
                    break
            if level and level <= 6:
                title = stripped[level:].strip()
                rows.append({"start_char": offset, "level": level, "title": title})
        offset += len(line)
    return rows


def collect_paragraph_starts(text: str) -> list[dict[str, int | str]]:
    """Paragraph boundary index for flat PDF text."""
    rows: list[dict[str, int | str]] = []
    start = 0
    for block in text.split("\n\n"):
        preview = block.replace("\n", " ")[:_PREVIEW_LEN]
        rows.append({"start_char": start, "preview": preview})
        start += len(block) + 2
    return rows


def _normalize_whitespace(value: str) -> str:
    """Collapse internal whitespace for stable section labels."""
    return " ".join(value.split())


def build_section_candidates(text: str) -> list[SectionCandidate]:
    """Deterministic section boundaries (format only, no semantic NLP)."""
    headings = collect_atx_heading_lines(text)
    boundaries: list[tuple[int, int, str, str]] = []

    if len(headings) >= 3:
        for row in headings:
            start = int(row["start_char"])
            level = int(row["level"])
            title = _normalize_whitespace(str(row.get("title") or ""))[:_LABEL_LEN]
            preview = title or text[start : start + _PREVIEW_LEN].replace("\n", " ")
            boundaries.append((start, level, title or preview[:_LABEL_LEN], preview[:_PREVIEW_LEN]))
    else:
        for row in collect_paragraph_starts(text)[:200]:
            start = int(row["start_char"])
            preview = str(row.get("preview") or "")
            label = _normalize_whitespace(preview)[:_LABEL_LEN]
            boundaries.append((start, 0, label, preview[:_PREVIEW_LEN]))

    if not boundaries:
        preview = text[:_PREVIEW_LEN].replace("\n", " ")
        boundaries.append((0, 1, preview[:_LABEL_LEN], preview))

    boundaries.sort(key=lambda item: item[0])
    seen: set[int] = set()
    deduped: list[tuple[int, int, str, str]] = []
    for start, level, label, preview in boundaries:
        if start in seen:
            continue
        seen.add(start)
        deduped.append((start, level, label, preview))

    return [
        SectionCandidate(
            id=f"c{index}",
            start_char=start,
            label=label,
            preview=preview,
            level=level,
        )
        for index, (start, level, label, preview) in enumerate(deduped)
    ]


def outline_for_prompt(candidates: list[SectionCandidate]) -> list[dict[str, int | str]]:
    """Compact outline rows sent to the structure LLM."""
    return [{"id": c.id, "level": c.level, "title": c.label} for c in candidates]


def candidates_for_prompt(candidates: list[SectionCandidate]) -> list[dict[str, str]]:
    """Id/label/preview rows for legacy prompt payloads."""
    return [{"id": c.id, "label": c.label, "preview": c.preview} for c in candidates]


def structure_context_fingerprint(session_context: dict[str, Any]) -> str:
    """Short hash of session context for structure cache keys."""
    payload = json.dumps(session_context, ensure_ascii=False, sort_keys=True, default=str)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:16]


def structure_cache_key(content_hash: str, purpose: str, context_fingerprint: str) -> str:
    """Versioned cache key tying content, purpose, and session fingerprint."""
    return f"v{_STRUCTURE_SCHEMA_VERSION}:{content_hash}:{purpose}:{context_fingerprint}"


def _gist_rollup_end_char(
    sorted_candidates: list[SectionCandidate],
    index: int,
    total_chars: int,
) -> int:
    """End char for gist rollup: next same-or-higher heading or document end."""
    level = sorted_candidates[index].level
    for j in range(index + 1, len(sorted_candidates)):
        if sorted_candidates[j].level <= level:
            return sorted_candidates[j].start_char
    return total_chars


def _dedupe_gist_selection_parent_wins(
    candidates: list[SectionCandidate],
    selected_ids: list[str],
    total_chars: int,
) -> list[str]:
    """Drop selected child sections covered by a selected parent rollup."""
    sorted_candidates = sorted(candidates, key=lambda c: c.start_char)
    index_by_id = {c.id: i for i, c in enumerate(sorted_candidates)}
    selected = [sid for sid in selected_ids if sid in index_by_id]
    drop: set[str] = set()
    for parent_id in selected:
        pi = index_by_id[parent_id]
        parent_level = sorted_candidates[pi].level
        parent_end = _gist_rollup_end_char(sorted_candidates, pi, total_chars)
        for child_id in selected:
            if child_id == parent_id:
                continue
            ci = index_by_id[child_id]
            if sorted_candidates[ci].level <= parent_level:
                continue
            if sorted_candidates[pi].start_char <= sorted_candidates[ci].start_char < parent_end:
                drop.add(child_id)
    return [sid for sid in selected_ids if sid not in drop]


def _enforce_max_sections(
    selection: DocumentSectionSelection,
    max_sections: int,
    *,
    purpose: StructurePurpose,
) -> DocumentSectionSelection:
    """Raise if the LLM selected more sections than allowed."""
    if max_sections <= 0 or len(selection.selected_section_ids) <= max_sections:
        return selection
    raise ValueError(
        f"{purpose} structure selected {len(selection.selected_section_ids)} sections "
        f"but max_sections={max_sections}"
    )


def build_structure_payload(
    text: str,
    content_hash: str,
    *,
    purpose: StructurePurpose,
    session_context: dict[str, Any],
    candidates: list[SectionCandidate],
) -> dict[str, Any]:
    """Build invoke payload for ``chains.document_structure``."""
    total = len(text)
    session_context_json = json.dumps(session_context, ensure_ascii=False, default=str)
    outline = outline_for_prompt(candidates)
    outline_json = json.dumps(
        {"total_chars": total, "content_hash": content_hash, "outline": outline},
        ensure_ascii=False,
    )

    if purpose in {"gist", "intradoc"}:
        max_sections = max_sections_for_purpose(purpose, len(candidates))
        candidates_json = "{}"
        body_block = _OUTLINE_BODY_OMITTED
    else:
        max_sections = 0
        candidates_json = "{}"
        body_block = _OUTLINE_BODY_OMITTED

    return {
        "purpose": purpose,
        "max_sections": max_sections,
        "session_context_json": session_context_json,
        "outline_json": outline_json,
        "candidates_json": candidates_json,
        "body_block": body_block,
        "total_chars": total,
        "content_hash": content_hash,
        "candidates": candidates_for_prompt(candidates),
    }


def materialize_sections_from_selection(
    candidates: list[SectionCandidate],
    selection: DocumentSectionSelection,
    *,
    purpose: StructurePurpose,
    total_chars: int,
) -> list[DocumentSection]:
    """Turn LLM selection into clipped ``DocumentSection`` spans."""
    if not candidates or total_chars <= 0:
        return []

    role_by_id = {entry.id: entry.role for entry in selection.section_roles}
    selected = set(selection.selected_section_ids)
    unknown = selected - {c.id for c in candidates}
    for bad_id in sorted(unknown):
        _log.warning("structure selection unknown candidate id=%s purpose=%s", bad_id, purpose)
    selected &= {c.id for c in candidates}

    if not selected:
        return []

    sorted_candidates = sorted(candidates, key=lambda c: c.start_char)
    sections: list[DocumentSection] = []
    for index, cand in enumerate(sorted_candidates):
        if purpose in {"gist", "intradoc"} and cand.id in selected:
            end = _gist_rollup_end_char(sorted_candidates, index, total_chars)
        else:
            next_start = (
                sorted_candidates[index + 1].start_char
                if index + 1 < len(sorted_candidates)
                else total_chars
            )
            end = next_start
        start = max(0, min(cand.start_char, total_chars))
        end = max(start, min(end, total_chars))
        if end <= start:
            continue
        is_selected = cand.id in selected
        include_gist = is_selected if purpose == "gist" else False
        include_intradoc = is_selected if purpose == "intradoc" else False
        sections.append(
            DocumentSection(
                id=cand.id,
                title=cand.label,
                start_char=start,
                end_char=end,
                role=role_by_id.get(cand.id, "other"),
                include_for_gist=include_gist,
                include_for_intradoc=include_intradoc,
            )
        )
    return sections


def validate_sections(sections: list[DocumentSection], total_chars: int) -> list[DocumentSection]:
    """Clamp section spans to document bounds and drop empty ranges."""
    if not sections or total_chars <= 0:
        return []
    cleaned: list[DocumentSection] = []
    for raw in sorted(sections, key=lambda s: s.start_char):
        start = max(0, min(raw.start_char, total_chars))
        end = max(start, min(raw.end_char, total_chars))
        if end <= start:
            continue
        cleaned.append(
            DocumentSection(
                id=raw.id,
                title=raw.title,
                start_char=start,
                end_char=end,
                role=raw.role or "other",
                include_for_gist=raw.include_for_gist,
                include_for_intradoc=raw.include_for_intradoc,
            )
        )
    return cleaned


def text_from_sections(text: str, sections: list[DocumentSection], *, flag: str) -> str:
    """Concatenate section bodies where ``include_for_*`` flag is true."""
    parts: list[str] = []
    for section in sections:
        if not getattr(section, flag):
            continue
        parts.append(text[section.start_char : section.end_char].strip())
    return "\n\n".join(p for p in parts if p)


def resolve_document_structure(
    text: str,
    content_hash: str,
    *,
    purpose: StructurePurpose,
    session_context: dict[str, Any],
    chain_invoke: Callable[[dict[str, Any]], DocumentSectionSelection],
    checkpoint: Callable[[], None] | None = None,
) -> tuple[DocumentStructureResult, float]:
    """Cache-aware structure resolution: candidates, LLM invoke, materialize."""
    if not session_context:
        raise ValueError("session_context is required for document structure selection")

    fingerprint = structure_context_fingerprint(session_context)
    cache_key = structure_cache_key(content_hash, purpose, fingerprint)
    cached = fetch_cache.get_structure(cache_key)
    if cached and cached.get("sections") is not None:
        log_phase(
            "ingest",
            "structure_cache_hit",
            0.0,
            content_hash=content_hash,
            purpose=purpose,
            structure_schema_version=_STRUCTURE_SCHEMA_VERSION,
        )
        return DocumentStructureResult.model_validate(cached), 0.0

    candidates = build_section_candidates(text)
    max_sections = max_sections_for_purpose(purpose, len(candidates))
    payload = build_structure_payload(
        text,
        content_hash,
        purpose=purpose,
        session_context=session_context,
        candidates=candidates,
    )
    if checkpoint:
        checkpoint()
    start = time.perf_counter()
    selection = chain_invoke(payload)
    if purpose in {"gist", "intradoc"} and max_sections > 0:
        deduped_ids = _dedupe_gist_selection_parent_wins(
            candidates,
            selection.selected_section_ids,
            len(text),
        )
        role_by_id = {entry.id: entry.role for entry in selection.section_roles}
        selection = DocumentSectionSelection(
            selected_section_ids=deduped_ids,
            section_roles=[
                SectionRoleEntry(id=sid, role=role_by_id.get(sid, "other")) for sid in deduped_ids
            ],
        )
        selection = _enforce_max_sections(selection, max_sections, purpose=purpose)

    sections = materialize_sections_from_selection(
        candidates,
        selection,
        purpose=purpose,
        total_chars=len(text),
    )
    if not sections:
        raise ValueError(
            "structure selection returned no sections for purpose="
            f"{purpose} (selected_section_ids={selection.selected_section_ids!r})"
        )
    result = DocumentStructureResult(sections=validate_sections(sections, len(text)))
    ms = (time.perf_counter() - start) * 1000
    fetch_cache.set_structure(cache_key, result.model_dump())
    selected_count = sum(
        1
        for s in result.sections
        if (s.include_for_gist if purpose == "gist" else s.include_for_intradoc)
    )
    gist_char_count = (
        len(text_from_sections(text, result.sections, flag="include_for_gist"))
        if purpose == "gist"
        else None
    )
    intradoc_char_count = (
        len(text_from_sections(text, result.sections, flag="include_for_intradoc"))
        if purpose == "intradoc"
        else None
    )
    log_phase(
        "ingest",
        "structure_llm",
        ms,
        section_count=len(result.sections),
        selected_count=selected_count,
        candidate_count=len(candidates),
        content_hash=content_hash,
        purpose=purpose,
        structure_schema_version=_STRUCTURE_SCHEMA_VERSION,
        max_sections=max_sections or None,
        gist_char_count=gist_char_count,
        intradoc_char_count=intradoc_char_count,
    )
    if checkpoint:
        checkpoint()
    return result, ms
