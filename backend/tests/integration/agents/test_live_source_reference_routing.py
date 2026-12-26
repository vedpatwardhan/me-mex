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
    summary_plan = route_intent(
        "Give me a brief summary", gist_context, project_scoped, store=store
    )
    detailed_plan = route_intent(
        "Give me a detailed analysis", gist_context, project_scoped, store=store
    )
    assert summary_plan.tasks
    gist = summary_plan.tasks[0]
    assert (gist.worker, gist.intent, gist.dispatch) == ("gist", "create_gist", True)
    assert gist.source_field == "paper"
    assert gist.source_reference == "https://arxiv.org/pdf/2605.11550"
    assert detailed_plan.tasks
    intradoc = detailed_plan.tasks[0]
    assert (intradoc.worker, intradoc.intent, intradoc.dispatch) == (
        "intradoc",
        "create_intradoc",
        True,
    )
