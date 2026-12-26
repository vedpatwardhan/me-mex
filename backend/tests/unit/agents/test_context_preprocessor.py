from app.agents.routing.context_preprocessor import (
    apply_custom_fields_to_text,
    project_scope_complete,
)


def test_apply_custom_fields_to_text_appends_pairs():
    out = apply_custom_fields_to_text("hello", {"custom_fields": {"paper": "https://x"}})
    assert "hello" in out
    assert "paper=https://x" in out


def test_project_scope_complete():
    assert project_scope_complete("") is False
    assert project_scope_complete("Robotics.") is True
