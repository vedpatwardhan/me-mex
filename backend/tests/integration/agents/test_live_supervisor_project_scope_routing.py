"""Live Supervisor routes scope and retrieval without post-LLM plan rewrites."""

import pytest
from app.agents.routing.supervisor_prep import plan_incomplete
from app.agents.workers import route_intent
from app.config import settings
from app.models import Project

pytestmark = [pytest.mark.llm, pytest.mark.xdist_group(name="llm")]


def _skip_unless_live():
    if settings.CHAT_LLM_MODE != "live":
        pytest.skip("CHAT_LLM_MODE is not live (set in backend/.env.test)")
    if not settings.colab_inference_configured:
        pytest.skip("COLAB_INFERENCE_BASE_URL is not set in backend/.env.test")


def _primary_task(utterance: str, *, introduction: str, store):
    _skip_unless_live()
    project = Project(_id="live-scope-route", name="n", introduction=introduction)
    ctx = {
        "custom_fields": {},
        "session_state": {
            "active_jobs": [],
            "recent_jobs": [],
            "pending_approval_count": 0,
        },
    }
    plan = route_intent(utterance, ctx, project, store=store)
    assert not plan_incomplete(plan, ctx), plan.model_dump()
    assert plan.tasks, plan.model_dump()
    return plan.tasks[0]


@pytest.mark.llm
def test_live_supervisor_scope_onboarding_when_intro_empty(store):
    task = _primary_task(
        "My project studies robotic manipulation and sim-to-real transfer for warehouse picking.",
        introduction="",
        store=store,
    )
    assert task.worker == "project_scope"
    assert task.intent == "save_scope"
    assert task.dispatch is True


@pytest.mark.llm
def test_live_supervisor_retrieval_when_scope_committed(store):
    task = _primary_task(
        "What in the knowledge graph relates to grasping and manipulation?",
        introduction="Robotics manipulation and sim-to-real research.",
        store=store,
    )
    assert task.worker == "retrieval"
    assert task.intent == "query_related"
    assert task.dispatch is True


@pytest.mark.llm
def test_live_supervisor_scope_revision_when_committed(store):
    task = _primary_task(
        "Start over — this project is computational biology, not robotics.",
        introduction="Robotics manipulation baseline scope.",
        store=store,
    )
    assert task.worker == "project_scope"
    assert task.intent == "save_scope"
    assert task.dispatch is True
