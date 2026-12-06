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
from app.llm.budget import passage_chunk_size_chars
from app.llm.schemas import DocumentSection, DocumentSectionSelection, DocumentStructureResult
from app.services.phase_timing import log_phase

_log = logging.getLogger(__name__)

StructurePurpose = Literal["gist", "intradoc"]

_PREVIEW_LEN = 100
_LABEL_LEN = 80
_LEAD_CHARS = 4500
_TAIL_CHARS = 2500
_STRUCTURE_SCHEMA_VERSION = 2


@dataclass(frozen=True)
class SectionCandidate:
    id: str
    start_char: int
    label: str
    preview: str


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
    return " ".join(value.split())


def build_section_candidates(text: str) -> list[SectionCandidate]:
    """Deterministic section boundaries (format only, no semantic NLP)."""
    headings = collect_atx_heading_lines(text)
    boundaries: list[tuple[int, str, str]] = []

    if len(headings) >= 3:
        for row in headings:
            start = int(row["start_char"])
            title = _normalize_whitespace(str(row.get("title") or ""))[:_LABEL_LEN]
            preview = title or text[start : start + _PREVIEW_LEN].replace("\n", " ")
            boundaries.append((start, title or preview[:_LABEL_LEN], preview[:_PREVIEW_LEN]))
    else:
        for row in collect_paragraph_starts(text)[:200]:
            start = int(row["start_char"])
            preview = str(row.get("preview") or "")
            label = _normalize_whitespace(preview)[:_LABEL_LEN]
            boundaries.append((start, label, preview[:_PREVIEW_LEN]))

    if not boundaries:
        preview = text[:_PREVIEW_LEN].replace("\n", " ")
        boundaries.append((0, preview[:_LABEL_LEN], preview))

    boundaries.sort(key=lambda item: item[0])
    seen: set[int] = set()
    deduped: list[tuple[int, str, str]] = []
    for start, label, preview in boundaries:
        if start in seen:
            continue
        seen.add(start)
        deduped.append((start, label, preview))

    return [
        SectionCandidate(
            id=f"c{index}",
            start_char=start,
            label=label,
            preview=preview,
        )
        for index, (start, label, preview) in enumerate(deduped)
    ]


def candidates_for_prompt(candidates: list[SectionCandidate]) -> list[dict[str, str]]:
    return [{"id": c.id, "label": c.label, "preview": c.preview} for c in candidates]


def structure_context_fingerprint(session_context: dict[str, Any]) -> str:
    payload = json.dumps(session_context, ensure_ascii=False, sort_keys=True, default=str)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:16]


def structure_cache_key(content_hash: str, purpose: str, context_fingerprint: str) -> str:
    return f"v{_STRUCTURE_SCHEMA_VERSION}:{content_hash}:{purpose}:{context_fingerprint}"


def build_structure_payload(
    text: str,
    content_hash: str,
    *,
    purpose: StructurePurpose,
    session_context: dict[str, Any],
    candidates: list[SectionCandidate],
) -> dict[str, Any]:
    total = len(text)
    candidates_json = json.dumps(
        {
            "total_chars": total,
            "content_hash": content_hash,
            "candidates": candidates_for_prompt(candidates),
        },
        ensure_ascii=False,
    )
    session_context_json = json.dumps(session_context, ensure_ascii=False, default=str)

    budget = max(2000, passage_chunk_size_chars() * 2)
    body_budget = max(500, budget - len(candidates_json) - len(session_context_json) - 200)
    lead = text[: min(_LEAD_CHARS, body_budget // 2, total)]
    tail_budget = min(_TAIL_CHARS, body_budget - len(lead) - 80, total)
    tail = text[max(0, total - tail_budget) :] if tail_budget > 0 else ""
    omitted = total - len(lead) - len(tail)
    body_parts = [f"=== LEAD ({len(lead)} chars) ===\n{lead}"]
    if omitted > 0:
        body_parts.append(f"\n… [{omitted} chars omitted] …\n")
    if tail:
        body_parts.append(f"=== TAIL ({len(tail)} chars) ===\n{tail}")
    body_block = "".join(body_parts)
    return {
        "purpose": purpose,
        "session_context_json": session_context_json,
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
        next_start = (
            sorted_candidates[index + 1].start_char
            if index + 1 < len(sorted_candidates)
            else total_chars
        )
        start = max(0, min(cand.start_char, total_chars))
        end = max(start, min(next_start, total_chars))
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
    parts: list[str] = []
    for section in sections:
        if not getattr(section, flag):
            continue
        parts.append(text[section.start_char : section.end_char].strip())
    return "\n\n".join(p for p in parts if p)


def fallback_whole_document(text: str) -> DocumentStructureResult:
    total = len(text)
    return DocumentStructureResult(
        sections=[
            DocumentSection(
                id="c0",
                title="Document",
                start_char=0,
                end_char=total,
                role="body",
                include_for_gist=True,
                include_for_intradoc=True,
            )
        ]
    )


def resolve_document_structure(
    text: str,
    content_hash: str,
    *,
    purpose: StructurePurpose,
    session_context: dict[str, Any],
    chain_invoke: Callable[[dict[str, Any]], DocumentSectionSelection],
    checkpoint: Callable[[], None] | None = None,
) -> tuple[DocumentStructureResult, float]:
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
    try:
        selection = chain_invoke(payload)
        sections = materialize_sections_from_selection(
            candidates,
            selection,
            purpose=purpose,
            total_chars=len(text),
        )
        if not sections:
            result = fallback_whole_document(text)
        else:
            result = DocumentStructureResult(sections=validate_sections(sections, len(text)))
    except Exception:  # noqa: BLE001
        log_phase("ingest", "structure_llm_error", (time.perf_counter() - start) * 1000)
        result = fallback_whole_document(text)
    ms = (time.perf_counter() - start) * 1000
    fetch_cache.set_structure(cache_key, result.model_dump())
    selected_count = sum(
        1
        for s in result.sections
        if (s.include_for_gist if purpose == "gist" else s.include_for_intradoc)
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
    )
    if checkpoint:
        checkpoint()
    return result, ms
