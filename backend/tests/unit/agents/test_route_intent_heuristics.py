"""Post-supervisor route heuristics without invoking Colab."""

from app.agents.routing.supervisor_invoke import supervisor_plan_on_invoke_failure
from app.agents.workers import reconcile_supervisor_source_fields
from app.llm.schemas import (
    INTENT_DESCRIPTIONS,
    INTENTS_BY_WORKER,
    WorkerRoute,
    format_worker_route_intent_guide,
)
from app.prompts import load_prompt


def test_supervisor_source_selection_cannot_invent_a_url():
    decision = WorkerRoute(
        worker="gist",
        intent="create_gist",
        dispatch=True,
        source_field="reading_material",
        source_reference="https://example.org/invented.pdf",
    )
    resolved = reconcile_supervisor_source_fields(
        decision,
        text="Summarize the attached paper.",
        fields={"reading_material": "https://example.org/supplied.pdf"},
    )
    assert resolved.source_reference is None
    assert "does not match" in (resolved.source_error or "")


def test_supervisor_source_selection_validates_arbitrary_custom_field():
    source_url = "https://example.org/selected.pdf"
    decision = WorkerRoute(
        worker="gist",
        intent="create_gist",
        dispatch=True,
        source_field="background_reading",
        source_reference=source_url,
    )
    resolved = reconcile_supervisor_source_fields(
        decision,
        text="Please summarize the paper I attached.",
        fields={"background_reading": source_url},
    )
    assert resolved.source_field == "background_reading"
    assert resolved.source_reference == source_url
    assert resolved.source_error is None


def test_supervisor_invoke_failure_falls_back_to_conversation_only():
    plan = supervisor_plan_on_invoke_failure()
    assert plan.source_error == "supervisor_invoke_failed"
    assert plan.tasks == []


def test_intent_descriptions_cover_every_literal():
    for worker, intents in INTENTS_BY_WORKER.items():
        assert worker in INTENT_DESCRIPTIONS
        for intent in intents:
            assert intent in INTENT_DESCRIPTIONS[worker]
            assert INTENT_DESCRIPTIONS[worker][intent].strip()


def test_worker_route_prompt_covers_scope_and_tasks():
    guide = format_worker_route_intent_guide()
    prompt = load_prompt("worker_route", project_scope="x", intent_guide=guide)
    assert "project_scope_status" in prompt
    assert "`tasks`" in prompt
    assert "Chained gist" in prompt
    assert "resolved_refs" in prompt
    assert "x" in prompt
    assert "gist-only ROOT" in prompt
    assert "`create_mutable`" in prompt
    assert INTENT_DESCRIPTIONS["gist"]["create_gist"] in prompt
