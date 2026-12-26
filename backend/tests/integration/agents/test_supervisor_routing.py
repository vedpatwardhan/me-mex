import pytest
from app.agents.workers import route_intent


@pytest.mark.llm
@pytest.mark.xdist_group(name="llm")
def test_live_supervisor_routes_gist_with_url(project_scoped, store):
    decision = route_intent(
        "Give me a short summary of this paper",
        {
            "custom_fields": {"paper": "https://arxiv.org/pdf/2605.11550"},
        },
        project_scoped,
        store=store,
    )
    assert decision.worker == "gist"
    assert decision.dispatch is True


@pytest.mark.llm
@pytest.mark.xdist_group(name="llm")
def test_live_supervisor_routes_retrieval(project_scoped, store):
    decision = route_intent(
        "What relates to manipulation in the graph?",
        {"custom_fields": {}},
        project_scoped,
        store=store,
    )
    assert decision.worker == "retrieval"
    assert decision.dispatch is True
