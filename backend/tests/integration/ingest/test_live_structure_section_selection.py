"""Live LLM section selection for ingest structure (no chain stubbing)."""

import pytest
from app.agents.routing_payload import build_structure_session_context
from app.config import settings
from app.ingest.document_structure import (
    build_section_candidates,
    max_sections_for_gist,
    resolve_document_structure,
    text_from_sections,
)
from app.llm import get_chains

pytestmark = [pytest.mark.live_llm, pytest.mark.xdist_group(name="live_llm")]


def _skip_unless_live():
    if settings.CHAT_LLM_MODE != "live":
        pytest.skip("CHAT_LLM_MODE is not live (set in backend/.env.test)")
    if not settings.colab_inference_configured:
        pytest.skip("COLAB_INFERENCE_BASE_URL is not set in backend/.env.test")


@pytest.mark.live_llm
def test_live_structure_selection_materializes_gist_body(store, project):
    _skip_unless_live()
    text = (
        "# Sample Paper\n\n"
        "## Abstract\n\n"
        "We study widgets.\n\n"
        "## Introduction\n\n"
        "Widgets matter.\n\n"
        "# References\n\n"
        "Prior work on widgets.\n"
    )
    content_hash = "live-structure-fixture"
    session_context = build_structure_session_context(
        {"routing_memory": {"summary": "", "recent_turns": []}, "session_state": {}},
        current_utterance=(
            "Give me a short gist of abstract and introduction only; "
            "do not include the References section."
        ),
        project_id=project.id,
        thread_id="live-structure-thread",
    )
    candidates = build_section_candidates(text)
    assert len(candidates) >= 4

    structure, ms = resolve_document_structure(
        text,
        content_hash,
        purpose="gist",
        session_context=session_context,
        chain_invoke=lambda payload: get_chains().document_structure.invoke(payload),
    )
    gist_sections = [s for s in structure.sections if s.include_for_gist]
    gist_body = text_from_sections(text, structure.sections, flag="include_for_gist")

    cap = max_sections_for_gist(len(candidates))
    assert ms >= 500, "structure selection should reach the live LLM, not fail locally"
    assert 1 <= len(gist_sections) <= cap, (
        f"gist should select 1..{cap} sections (parent rollup allowed), got {len(gist_sections)}"
    )
    assert gist_body.strip()
    assert "Prior work" not in gist_body, "gist body should omit the References block"
    assert len(gist_body) < len(text), "selection should omit some sections (e.g. references)"
    ref_section = next(s for s in structure.sections if s.title.lower().startswith("refer"))
    assert not ref_section.include_for_gist, (
        "references heading should not be selected for gist on this utterance"
    )
