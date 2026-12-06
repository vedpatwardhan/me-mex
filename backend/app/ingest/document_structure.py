"""document_structure LLM prep: outline-first prompt, span apply, gist/intradoc text selection."""

from __future__ import annotations

import json
import time
from collections.abc import Callable
from typing import Any

from app.ingest import fetch_cache
from app.llm.budget import passage_chunk_size_chars
from app.llm.schemas import DocumentSection, DocumentStructureResult
from app.services.phase_timing import log_phase

_PREVIEW_LEN = 100
_LEAD_CHARS = 4500
_TAIL_CHARS = 2500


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


def build_structure_payload(text: str, content_hash: str) -> dict[str, Any]:
    total = len(text)
    headings = collect_atx_heading_lines(text)
    outline: list[dict[str, Any]] = [
        {"kind": "heading", **row}
        for row in headings  # type: ignore[arg-type]
    ]
    if len(outline) < 3:
        for row in collect_paragraph_starts(text)[:200]:
            outline.append({"kind": "paragraph_start", **row})

    budget = max(2000, passage_chunk_size_chars() * 2)
    outline_json = json.dumps(
        {"total_chars": total, "content_hash": content_hash, "outline": outline},
        ensure_ascii=False,
    )
    body_budget = max(500, budget - len(outline_json) - 200)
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
        "outline_block": outline_json,
        "body_block": body_block,
        "total_chars": total,
        "content_hash": content_hash,
    }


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
                id="s0",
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
    chain_invoke: Callable[[dict[str, Any]], DocumentStructureResult],
    checkpoint: Callable[[], None] | None = None,
) -> tuple[DocumentStructureResult, float]:
    cached = fetch_cache.get_structure(content_hash)
    if cached and cached.get("sections") is not None:
        log_phase("ingest", "structure_cache_hit", 0.0, content_hash=content_hash)
        return DocumentStructureResult.model_validate(cached), 0.0

    payload = build_structure_payload(text, content_hash)
    if checkpoint:
        checkpoint()
    start = time.perf_counter()
    try:
        result = chain_invoke(payload)
    except Exception:  # noqa: BLE001 — any LLM/gateway failure falls back to whole-doc geometry
        log_phase("ingest", "structure_llm_error", (time.perf_counter() - start) * 1000)
        result = fallback_whole_document(text)
    ms = (time.perf_counter() - start) * 1000
    sections = validate_sections(result.sections, len(text))
    if not sections:
        result = fallback_whole_document(text)
    else:
        result = DocumentStructureResult(sections=sections)
    fetch_cache.set_structure(content_hash, result.model_dump())
    log_phase(
        "ingest",
        "structure_llm",
        ms,
        section_count=len(result.sections),
        content_hash=content_hash,
    )
    if checkpoint:
        checkpoint()
    return result, ms
