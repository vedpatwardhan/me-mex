from app.agents.scope.payload import (
    build_project_scope_llm_payload,
    finalize_scope_result,
)
from app.db import ToolContext
from app.llm.schemas import ProjectScopeResult


def test_scope_payload_uses_committed_introduction_as_baseline(store, project):
    committed = "Robotics manipulation for warehouse picking."
    store.update_project_scope(project.id, committed)
    ctx = ToolContext(project_id=project.id, thread_id="scope-baseline", store=store)
    payload = build_project_scope_llm_payload(
        ctx,
        "Clarify sim-to-real transfer.",
        context={},
    )

    assert payload["baseline_proposal"] == committed
    assert payload["committed_scope"] == committed
    assert payload["force_scope_rewrite"] is False


def test_scope_payload_passes_explicit_force_rewrite_flag(store, project):
    store.update_project_scope(project.id, "Existing project scope.")
    ctx = ToolContext(project_id=project.id, thread_id="scope-force-rewrite", store=store)

    payload = build_project_scope_llm_payload(
        ctx,
        "Move to another research area.",
        context={
            "supervisor_decision": {"scope_force_rewrite": True},
            "custom_fields": {},
        },
    )

    assert payload["baseline_proposal"] == "Existing project scope."
    assert payload["force_scope_rewrite"] is True


def test_project_scope_result_mode_fallbacks_and_force_override():
    result = ProjectScopeResult(
        revision_mode="incremental",
        proposed_introduction="Updated scope while preserving the baseline.",
    )
    assert finalize_scope_result(result, {"baseline_proposal": "Current scope"}).revision_mode == (
        "incremental"
    )
    assert finalize_scope_result(result, {"baseline_proposal": ""}).revision_mode == "replace"
    assert (
        finalize_scope_result(
            result,
            {"baseline_proposal": "Current scope", "force_scope_rewrite": True},
        ).revision_mode
        == "replace"
    )
