import pytest
from app.agents.workers import route_intent
from app.llm.schemas import SupervisorPlan


def _first_dispatch_task(plan: SupervisorPlan):
    for task in plan.tasks:
        if task.dispatch and task.worker != "conversation":
            return task
    return None


@pytest.mark.llm
@pytest.mark.xdist_group(name="llm")
def test_live_supervisor_routes_gist_with_url(project_scoped, store):
    plan = route_intent(
        "Give me a short summary of this paper",
        {
            "custom_fields": {"paper": "https://arxiv.org/pdf/2605.11550"},
        },
        project_scoped,
        store=store,
    )
    assert isinstance(plan, SupervisorPlan)
    task = _first_dispatch_task(plan)
    assert task is not None
    assert task.worker == "gist"
    assert task.dispatch is True


@pytest.mark.llm
@pytest.mark.xdist_group(name="llm")
def test_live_supervisor_routes_retrieval(project_scoped, store):
    plan = route_intent(
        "What relates to manipulation in the graph?",
        {"custom_fields": {}},
        project_scoped,
        store=store,
    )
    assert isinstance(plan, SupervisorPlan)
    task = _first_dispatch_task(plan)
    assert task is not None
    assert task.worker == "retrieval"
    assert task.dispatch is True
