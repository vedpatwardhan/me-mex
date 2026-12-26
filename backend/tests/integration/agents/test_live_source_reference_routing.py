"""Live supervisor routing for gist vs intradoc and source field binding."""

import pytest
from app.agents.workers import route_intent
from app.config import settings

pytestmark = [pytest.mark.llm, pytest.mark.xdist_group(name="llm")]


def _skip_unless_live():
    if settings.CHAT_LLM_MODE != "live":
        pytest.skip("CHAT_LLM_MODE is not live (set in backend/.env.test)")
    if not settings.colab_inference_configured:
        pytest.skip("COLAB_INFERENCE_BASE_URL is not set in backend/.env.test")


@pytest.mark.llm
def test_live_supervisor_route_resolves_summary_and_deep_analysis(project_scoped, store):
    _skip_unless_live()
    paper = "https://arxiv.org/pdf/2605.11550"
    gist_context = {"custom_fields": {"paper": paper}}
    summary = route_intent("Give me a brief summary", gist_context, project_scoped, store=store)
    detailed = route_intent(
        "Give me a detailed analysis", gist_context, project_scoped, store=store
    )
    assert (summary.worker, summary.intent, summary.dispatch) == ("gist", "source_summary", True)
    assert summary.source_field == "paper"
    assert summary.source_reference == "https://arxiv.org/pdf/2605.11550"
    assert (detailed.worker, detailed.intent, detailed.dispatch) == (
        "intradoc",
        "source_analysis",
        True,
    )
