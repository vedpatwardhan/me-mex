import json

import pytest
from app.agents.routing_payload import build_structure_session_context
from app.ingest import fetch_cache
from app.ingest.document_structure import (
    build_section_candidates,
    build_structure_payload,
    collect_atx_heading_lines,
    materialize_sections_from_selection,
    resolve_document_structure,
    structure_cache_key,
    structure_context_fingerprint,
    text_from_sections,
    validate_sections,
)
from app.llm.schemas import (
    DocumentSection,
    DocumentSectionSelection,
    DocumentStructureResult,
    SectionRoleEntry,
)


def test_collect_atx_heading_lines():
    text = "# Title\n\n## Intro\n\nBody\n"
    rows = collect_atx_heading_lines(text)
    assert len(rows) == 2
    assert rows[0]["title"] == "Title"
    assert rows[1]["title"] == "Intro"


def test_build_section_candidates_uses_headings_when_present():
    text = "# A\n\nx\n\n# B\n\ny\n\n# C\n\nz"
    candidates = build_section_candidates(text)
    assert [c.id for c in candidates] == ["c0", "c1", "c2"]
    assert candidates[0].start_char == 0


def test_materialize_sections_sets_gist_flags():
    text = "p1\n\np2\n\np3"
    candidates = build_section_candidates(text)
    selection = DocumentSectionSelection(
        selected_section_ids=["c1"],
        section_roles=[SectionRoleEntry(id="c1", role="body")],
    )
    sections = materialize_sections_from_selection(
        candidates,
        selection,
        purpose="gist",
        total_chars=len(text),
    )
    gist_sections = [s for s in sections if s.include_for_gist]
    assert len(gist_sections) == 1
    assert gist_sections[0].id == "c1"
    assert gist_sections[0].role == "body"


def test_validate_sections_clamps_and_sorts():
    sections = validate_sections(
        [
            DocumentSection(
                id="b",
                title="B",
                start_char=60,
                end_char=90,
                role="body",
                include_for_gist=True,
                include_for_intradoc=True,
            ),
            DocumentSection(
                id="a",
                title="A",
                start_char=0,
                end_char=30,
                role="abstract",
                include_for_gist=True,
                include_for_intradoc=True,
            ),
        ],
        total_chars=100,
    )
    assert sections[0].start_char == 0
    assert sections[1].start_char == 60


def test_text_from_sections_respects_gist_flag():
    text = "ABCDE"
    sections = [
        DocumentSection(
            id="c0",
            title="A",
            start_char=0,
            end_char=2,
            role="abstract",
            include_for_gist=True,
            include_for_intradoc=True,
        ),
        DocumentSection(
            id="c1",
            title="R",
            start_char=2,
            end_char=5,
            role="references",
            include_for_gist=False,
            include_for_intradoc=False,
        ),
    ]
    assert text_from_sections(text, sections, flag="include_for_gist") == "AB"


def test_build_structure_payload_includes_session_context():
    body = "word " * 2000
    text = f"# Title\n\n## Section\n\n{body}"
    candidates = build_section_candidates(text)
    session_context = {"current_utterance": "summarize", "routing_memory": {"summary": "x"}}
    payload = build_structure_payload(
        text,
        "abc123",
        purpose="gist",
        session_context=session_context,
        candidates=candidates,
    )
    assert payload["purpose"] == "gist"
    assert "candidates" in json.loads(payload["candidates_json"])
    assert "LEAD" in payload["body_block"]
    assert "summarize" in payload["session_context_json"]


def test_structure_cache_key_and_fingerprint():
    ctx = {"a": 1, "b": "two"}
    fp = structure_context_fingerprint(ctx)
    key = structure_cache_key("hash1", "gist", fp)
    assert key.startswith("v2:")
    assert "gist" in key


def test_structure_cache_round_trip():
    fetch_cache.clear_caches()
    artifact = DocumentStructureResult(
        sections=[
            DocumentSection(
                id="c0",
                title="Doc",
                start_char=0,
                end_char=10,
                role="body",
                include_for_gist=True,
                include_for_intradoc=True,
            )
        ]
    )
    cache_key = structure_cache_key("hash1", "gist", "fp1")
    fetch_cache.set_structure(cache_key, artifact.model_dump())
    loaded = fetch_cache.get_structure(cache_key)
    assert loaded is not None
    assert len(loaded["sections"]) == 1


def test_resolve_document_structure_surfaces_chain_errors():
    def boom(_payload):
        raise KeyError("Input to ChatPromptTemplate is missing variables")

    with pytest.raises(KeyError):
        resolve_document_structure(
            "# T\n\n## A\n\nx",
            "err-hash",
            purpose="gist",
            session_context={"current_utterance": "gist"},
            chain_invoke=boom,
        )


def test_build_structure_session_context_non_empty(store, project):
    ctx = build_structure_session_context(
        {"session_state": {"active_jobs": []}, "routing_memory": {"summary": "hi"}},
        current_utterance="read methods",
        project_id=project.id,
        thread_id="structure-ctx-thread",
    )
    assert ctx["current_utterance"] == "read methods"
    assert ctx["routing_memory"]["summary"] == "hi"
    assert "project_scope_snippet" in ctx
