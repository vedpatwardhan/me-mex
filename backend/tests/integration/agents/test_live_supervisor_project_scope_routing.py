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
    return plan.tasks


@pytest.mark.llm
def test_live_supervisor_scope_onboarding_when_intro_empty(store):
    tasks = _primary_task(
        "My project studies robotic manipulation and sim-to-real transfer for warehouse picking.",
        introduction="",
        store=store,
    )
    scope_rows = [
        t for t in tasks if t.worker == "project_scope" and t.intent == "save_scope" and t.dispatch
    ]
    assert len(scope_rows) == 1, [t.model_dump() for t in tasks]
    assert all(t.intent != "update_scope" for t in tasks), [t.model_dump() for t in tasks]
    conv = [
        t
        for t in tasks
        if t.worker == "conversation" and t.intent == "conversation" and not t.dispatch
    ]
    assert len(conv) == 1 and (conv[0].reply or conv[0].content)


@pytest.mark.llm
def test_live_supervisor_retrieval_when_scope_committed(store):
    tasks = _primary_task(
        "What in the knowledge graph relates to grasping and manipulation?",
        introduction="Robotics manipulation and sim-to-real research.",
        store=store,
    )
    retrieval = [
        t for t in tasks if t.worker == "retrieval" and t.intent == "query_related" and t.dispatch
    ]
    assert len(retrieval) == 1, [t.model_dump() for t in tasks]


@pytest.mark.llm
def test_live_supervisor_scope_revision_when_committed(store):
    tasks = _primary_task(
        "Start over — this project is computational biology, not robotics.",
        introduction="Robotics manipulation baseline scope.",
        store=store,
    )
    scope_rows = [
        t
        for t in tasks
        if t.worker == "project_scope" and t.intent == "update_scope" and t.dispatch
    ]
    assert len(scope_rows) == 1, [t.model_dump() for t in tasks]
    assert all(t.intent != "save_scope" for t in scope_rows), [t.model_dump() for t in tasks]
