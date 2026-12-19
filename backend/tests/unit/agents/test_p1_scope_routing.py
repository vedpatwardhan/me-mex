from app.agents.context_preprocessor import apply_p1_scope_routing, boost_scope_onboarding_route
from app.llm.schemas import WorkerRoute
from app.models import Project


def test_empty_scope_blocks_gist_write_worker():
    project = Project(_id="p", name="n", introduction="")
    decision, worker, scope_blocked = apply_p1_scope_routing(
        WorkerRoute(worker="gist", intent="source_summary", dispatch=True),
        introduction=project.introduction,
        effective_text="Summarize this paper.",
        context_json={},
    )
    assert worker == "project_scope"
    assert decision.worker == "project_scope"
    assert decision.dispatch is True
    assert scope_blocked is False


def test_boost_scope_onboarding_from_explicit_scope_utterance():
    decision = boost_scope_onboarding_route(
        "",
        WorkerRoute(worker="conversation", intent="conversation", dispatch=False, reply="ok"),
        "My project scope is warehouse robotics.",
    )
    assert decision.worker == "project_scope"
    assert decision.dispatch is True
    assert decision.reply is None


def test_committed_scope_does_not_override_conversation_route():
    project = Project(_id="p", name="n", introduction="Robotics manipulation baseline.")
    decision, worker, scope_blocked = apply_p1_scope_routing(
        WorkerRoute(worker="conversation", intent="conversation", dispatch=False),
        introduction=project.introduction,
        effective_text="The project scope is done; what is next?",
        context_json={},
    )
    assert worker == "conversation"
    assert decision.worker == "conversation"
    assert scope_blocked is False
