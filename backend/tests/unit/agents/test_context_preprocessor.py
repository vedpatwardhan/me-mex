from app.agents.routing.context_preprocessor import project_scope_complete


def test_project_scope_complete():
    assert project_scope_complete("") is False
    assert project_scope_complete("Robotics.") is True
