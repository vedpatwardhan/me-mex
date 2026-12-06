from app.ingest import fetch_cache
from app.ingest.document_structure import (
    build_structure_payload,
    collect_atx_heading_lines,
    text_from_sections,
    validate_sections,
)
from app.llm.schemas import DocumentSection, DocumentStructureResult


def test_collect_atx_heading_lines():
    text = "# Title\n\n## Intro\n\nBody\n"
    rows = collect_atx_heading_lines(text)
    assert len(rows) == 2
    assert rows[0]["title"] == "Title"
    assert rows[1]["title"] == "Intro"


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
            id="s0",
            title="A",
            start_char=0,
            end_char=2,
            role="abstract",
            include_for_gist=True,
            include_for_intradoc=True,
        ),
        DocumentSection(
            id="s1",
            title="R",
            start_char=2,
            end_char=5,
            role="references",
            include_for_gist=False,
            include_for_intradoc=False,
        ),
    ]
    assert text_from_sections(text, sections, flag="include_for_gist") == "AB"


def test_build_structure_payload_outline_first():
    body = "word " * 2000
    text = f"# Title\n\n## Section\n\n{body}"
    payload = build_structure_payload(text, "abc123")
    assert "outline" in payload["outline_block"]
    assert payload["total_chars"] == len(text)
    assert "LEAD" in payload["body_block"]


def test_structure_cache_round_trip():
    fetch_cache.clear_caches()
    artifact = DocumentStructureResult(
        sections=[
            DocumentSection(
                id="s0",
                title="Doc",
                start_char=0,
                end_char=10,
                role="body",
                include_for_gist=True,
                include_for_intradoc=True,
            )
        ]
    )
    fetch_cache.set_structure("hash1", artifact.model_dump())
    loaded = fetch_cache.get_structure("hash1")
    assert loaded is not None
    assert len(loaded["sections"]) == 1
