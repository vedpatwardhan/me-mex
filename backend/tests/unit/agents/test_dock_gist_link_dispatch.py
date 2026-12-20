"""Dock graph enqueues gist + pending link when Supervisor plan is valid (no live LLM)."""

from unittest.mock import patch

from app.agents.dock.dock_graph import invoke_dock_turn_graph
from app.llm.schemas import DispatchTask, WorkerRoute


@patch("app.agents.dock.dock_turn_execute.job_runtime.dispatch_background_worker")
@patch("app.agents.dock.dock_turn_execute.job_runtime.create_pending_job")
@patch("app.agents.dock.dock_graph.resolve_turn_route")
def test_invoke_dock_gist_link_creates_pending_link_sse_path(
    mock_route,
    mock_pending,
    mock_dispatch,
    store,
    project_scoped,
):
    project_id = project_scoped.id
    thread_id = "dock-gist-link-unit"
    paper = "https://arxiv.org/pdf/2610.38568"
    genesis_id = project_scoped.genesis_node_id

    decision = WorkerRoute(
        worker="conversation",
        intent="conversation",
        dispatch=False,
        multi_action=True,
        dispatch_tasks=[
            DispatchTask(
                worker="gist",
                intent="source_summary",
                dispatch=True,
                source_field="paper",
                source_reference=paper,
            ),
            DispatchTask(
                worker="link",
                intent="link",
                dispatch=True,
                defer=True,
                after_affinity_keys=["gist"],
                source_field="paper",
                source_reference=paper,
                target_ids=[genesis_id],
            ),
        ],
    )
    mock_route.return_value = (decision, f"summary\npaper={paper}", False)

    gist_job = {
        "job_id": "job_gist_unit",
        "worker": "gist",
        "status": "running",
        "thread_id": thread_id,
        "project_id": project_id,
    }
    pending_job = {
        "job_id": "job_link_pending_unit",
        "worker": "link",
        "status": "pending",
        "thread_id": thread_id,
        "project_id": project_id,
        "blocked_by_job_ids": ["job_gist_unit"],
    }

    def _dispatch(**_kwargs):
        return gist_job

    def _pending(**_kwargs):
        return pending_job

    mock_dispatch.side_effect = _dispatch
    mock_pending.side_effect = _pending

    final = invoke_dock_turn_graph(
        text="summary and genesis",
        context_json={
            "active_project_id": project_id,
            "custom_fields": {"paper": paper},
        },
        project_id=project_id,
        thread_id=thread_id,
        turn_id="turn-gist-link",
    )

    assert final.get("dispatch_pending") is True
    assert mock_dispatch.called
    assert mock_pending.called
    dispatched = list(final.get("dispatched_jobs") or [])
    sources = {row.get("source") for row in dispatched}
    assert "dispatch" in sources
    assert "pending" in sources
    job_ids = list(final.get("job_ids") or [])
    assert "job_gist_unit" in job_ids
    assert "job_link_pending_unit" in job_ids
