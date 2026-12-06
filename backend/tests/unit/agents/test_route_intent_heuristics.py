"""Post-supervisor route heuristics without invoking Colab."""

from app.agents.workers import (
    enrich_scope_conversation_dispatch,
    reconcile_supervisor_source_fields,
    supervisor_route_on_invoke_failure,
)
from app.llm.schemas import WorkerRoute
from app.prompts import load_prompt


def test_substantive_scope_draft_dispatches_even_if_supervisor_misses_dispatch_bit():
    decision = WorkerRoute(
        worker="project_scope",
        intent="scope_conversation",
        dispatch=False,
        content=(
            "The project studies recursive self-improvement in AI, including autonomous "
            "changes to algorithms, infrastructure, and research workflows."
        ),
    )
    resolved = enrich_scope_conversation_dispatch(decision)
    assert resolved.worker == "project_scope"
    assert resolved.dispatch is True


def test_short_scope_chit_chat_does_not_dispatch_approval_job():
    decision = WorkerRoute(
        worker="project_scope",
        intent="scope_conversation",
        dispatch=False,
        content="the",
    )
    resolved = enrich_scope_conversation_dispatch(decision)
    assert resolved.worker == "project_scope"
    assert resolved.dispatch is False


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


def test_committed_scope_prompt_disambiguates_acknowledgement_from_revision():
    prompt = load_prompt("worker_route")
    assert "Acknowledging that scope is complete" in prompt
    assert "what comes next" in prompt
    assert "context.routing_memory.recent_turns" in prompt
    assert "never put the source ROOT only in `target_ids`" in prompt
