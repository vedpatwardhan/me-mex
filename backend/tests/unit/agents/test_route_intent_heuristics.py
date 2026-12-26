"""Post-supervisor route heuristics without invoking Colab."""

from app.agents.routing.supervisor_invoke import supervisor_route_on_invoke_failure
from app.agents.workers import reconcile_supervisor_source_fields
from app.llm.schemas import WorkerRoute
from app.prompts import load_prompt


def test_supervisor_source_selection_cannot_invent_a_url():
    decision = WorkerRoute(
        worker="gist",
        intent="source_summary",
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
        intent="source_summary",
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
    decision = supervisor_route_on_invoke_failure()
    assert (decision.worker, decision.intent, decision.dispatch) == (
        "conversation",
        "conversation",
        False,
    )


def test_worker_route_prompt_covers_scope_and_dispatch_tasks():
    prompt = load_prompt("worker_route", project_scope="x")
    assert "project_scope_status" in prompt
    assert "dispatch_tasks" in prompt
    assert "Chained work overrides" in prompt
    assert "resolved_refs" in prompt
    assert "x" in prompt
