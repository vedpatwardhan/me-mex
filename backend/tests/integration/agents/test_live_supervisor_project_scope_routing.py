"""Live Supervisor routes scope and retrieval without post-LLM utterance overrides."""

import pytest
from app.agents.routing.supervisor_context import prepare_supervisor_fields
from app.agents.routing.supervisor_invoke import invoke_supervisor_route
from app.agents.routing.supervisor_routing_budget import plan_incomplete
from app.agents.turn.context import TurnContext
from app.agents.workers import apply_protocol_overrides, reconcile_supervisor_source_fields
from app.config import settings
from app.models import Project

pytestmark = [pytest.mark.llm, pytest.mark.xdist_group(name="llm")]


def _skip_unless_live():
    if settings.CHAT_LLM_MODE != "live":
        pytest.skip("CHAT_LLM_MODE is not live (set in backend/.env.test)")
    if not settings.colab_inference_configured:
        pytest.skip("COLAB_INFERENCE_BASE_URL is not set in backend/.env.test")


def _route(utterance: str, *, introduction: str) -> dict:
    _skip_unless_live()
    project = Project(_id="live-scope-route", name="n", introduction=introduction)
    turn: TurnContext = {
        "custom_fields": {},
        "session_state": {
            "active_jobs": [],
            "recent_jobs": [],
            "pending_approval_count": 0,
        },
    }
    binding = prepare_supervisor_fields(turn, project)
    decision = invoke_supervisor_route(utterance, turn, project=project, routing_binding=binding)
    decision = apply_protocol_overrides(decision, text=utterance, fields={})
    decision = reconcile_supervisor_source_fields(decision, text=utterance, fields={})
    assert not plan_incomplete(decision, turn), decision.model_dump()
    return decision.model_dump()


@pytest.mark.llm
def test_live_supervisor_scope_onboarding_when_intro_empty():
    raw = _route(
        "My project studies robotic manipulation and sim-to-real transfer for warehouse picking.",
        introduction="",
    )
    assert raw.get("worker") == "project_scope"
    assert raw.get("dispatch") is True


@pytest.mark.llm
def test_live_supervisor_retrieval_when_scope_committed():
    raw = _route(
        "What in the knowledge graph relates to grasping and manipulation?",
        introduction="Robotics manipulation and sim-to-real research.",
    )
    assert raw.get("worker") == "retrieval"
    assert raw.get("dispatch") is True


@pytest.mark.llm
def test_live_supervisor_scope_revision_when_committed():
    raw = _route(
        "Start over — this project is computational biology, not robotics.",
        introduction="Robotics manipulation baseline scope.",
    )
    assert raw.get("worker") == "project_scope"
    assert raw.get("dispatch") is True
