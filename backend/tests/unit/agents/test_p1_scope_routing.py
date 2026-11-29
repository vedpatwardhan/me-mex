from app.agents.context_preprocessor import apply_p1_scope_routing
from app.llm.schemas import WorkerRoute
from app.models import Project


def test_shorter_scope_onboarding_routes_scope_worker():
    project = Project(_id="p", name="n", introduction="")
    decision, worker, scope_blocked = apply_p1_scope_routing(
        WorkerRoute(worker="conversation", intent="conversation", dispatch=False),
        introduction=project.introduction,
        effective_text="Robotics manipulation and sim-to-real for warehouse picking.",
        context_json={},
    )
    assert worker == "project_scope"
    assert decision.dispatch is True
    assert scope_blocked is False


def test_scope_done_next_steps_stays_conversation():
    project = Project(_id="p", name="n", introduction="Robotics manipulation baseline.")
    decision, worker, _ = apply_p1_scope_routing(
        WorkerRoute(worker="conversation", intent="conversation", dispatch=False),
        introduction=project.introduction,
        effective_text="The project scope is done; what is next?",
        context_json={},
    )
    assert worker == "conversation"
    assert decision.dispatch is False


def test_scope_revision_routes_project_scope_worker():
    project = Project(_id="p", name="n", introduction="Robotics manipulation baseline.")
    decision, worker, _ = apply_p1_scope_routing(
        WorkerRoute(worker="conversation", intent="conversation", dispatch=False),
        introduction=project.introduction,
        effective_text="Start over — this project is computational biology, not robotics.",
        context_json={},
    )
    assert worker == "project_scope"
    assert decision.dispatch is True


def test_scoped_retrieval_question_routes_retrieval():
    project = Project(_id="p", name="n", introduction="Robotics manipulation scope.")
    decision, worker, scope_blocked = apply_p1_scope_routing(
        WorkerRoute(worker="conversation", intent="conversation", dispatch=False),
        introduction=project.introduction,
        effective_text="What relates to grasping?",
        context_json={},
    )
    assert worker == "retrieval"
    assert decision.dispatch is True
    assert scope_blocked is False


def test_substantive_empty_project_routes_scope_worker():
    project = Project(_id="p", name="n", introduction="")
    decision, worker, scope_blocked = apply_p1_scope_routing(
        WorkerRoute(worker="conversation", intent="conversation", dispatch=False),
        introduction=project.introduction,
        effective_text=(
            "My project studies recursive self-improvement in AI, including systems and infrastructure."
        ),
        context_json={},
    )
    assert worker == "project_scope"
    assert decision.dispatch is True
    assert scope_blocked is False
