import json

import pytest
from app.agents.routing.routing_payload import build_structure_session_context
from app.ingest import fetch_cache
from app.ingest.document_structure import (
    _GIST_BODY_OMITTED,
    build_section_candidates,
    build_structure_payload,
    collect_atx_heading_lines,
    materialize_sections_from_selection,
    max_sections_for_gist,
    max_sections_for_intradoc,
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
    assert candidates[0].level == 1


def test_max_sections_for_gist_formula():
    assert max_sections_for_gist(4) == 4
    assert max_sections_for_gist(10) == 6
    assert max_sections_for_gist(51) == 12


def test_max_sections_for_intradoc_formula():
    assert max_sections_for_intradoc(3) == 7
    assert max_sections_for_intradoc(12) == 10
    assert max_sections_for_intradoc(51) == 18


def test_intradoc_outline_only_payload():
    text = "# Title\n\n## Body\n\ncontent\n"
    candidates = build_section_candidates(text)
    payload = build_structure_payload(
        text,
        "h1",
        purpose="intradoc",
        session_context={"current_utterance": "deep read"},
        candidates=candidates,
    )
    assert payload["purpose"] == "intradoc"
    assert payload["max_sections"] == max_sections_for_intradoc(len(candidates))
    assert payload["candidates_json"] == "{}"
    assert payload["body_block"] == _GIST_BODY_OMITTED


def test_gist_rollup_includes_subsections_when_parent_selected():
    text = "# Title\n\n## Intro\n\nintro body\n\n### Detail\n\ndetail body\n\n## Appendix\n\njunk\n"
    candidates = build_section_candidates(text)
    intro = next(c for c in candidates if c.label == "Intro")
    selection = DocumentSectionSelection(
        selected_section_ids=[intro.id],
        section_roles=[SectionRoleEntry(id=intro.id, role="introduction")],
    )
    sections = materialize_sections_from_selection(
        candidates,
        selection,
        purpose="gist",
        total_chars=len(text),
    )
    gist_body = text_from_sections(text, sections, flag="include_for_gist")
    assert "intro body" in gist_body
    assert "detail body" in gist_body
    assert "junk" not in gist_body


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
    assert payload["max_sections"] >= 4
    outline = json.loads(payload["outline_json"])["outline"]
    assert outline[0]["level"] >= 0
    assert payload["body_block"] == _GIST_BODY_OMITTED
    assert payload["candidates_json"] == "{}"
    assert "summarize" in payload["session_context_json"]


def test_structure_cache_key_and_fingerprint():
    ctx = {"a": 1, "b": "two"}
    fp = structure_context_fingerprint(ctx)
    key = structure_cache_key("hash1", "gist", fp)
    assert key.startswith("v4:")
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


def test_resolve_document_structure_rejects_gist_over_max_sections():
    text = "# A\n\nx\n\n# B\n\ny\n\n# C\n\nz\n\n# D\n\nw"

    def too_many(_payload):
        return DocumentSectionSelection(
            selected_section_ids=["c0", "c1", "c2", "c3", "c4", "c5"],
            section_roles=[SectionRoleEntry(id=f"c{i}", role="body") for i in range(6)],
        )

    with pytest.raises(ValueError, match="max_sections"):
        resolve_document_structure(
            text,
            "cap-hash",
            purpose="gist",
            session_context={"current_utterance": "gist"},
            chain_invoke=too_many,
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
