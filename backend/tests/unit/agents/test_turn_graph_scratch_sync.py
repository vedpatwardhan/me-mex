from unittest.mock import patch

from app.agents.turn.graph import dispatch_tasks, invoke_turn_graph
from app.llm.schemas import RouteTask, SupervisorPlan


@patch("app.agents.turn.graph.resolve_turn_route")
def test_propose_reorg_runs_sync_on_dock_turn(mock_route, store, project_scoped):
    pid = project_scoped.id
    mock_route.return_value = (
        SupervisorPlan(
            reply=None,
            tasks=[
                RouteTask(
                    worker="reorg",
                    intent="propose_reorg",
                    dispatch=True,
                ),
                RouteTask(
                    worker="conversation",
                    intent="conversation",
                    dispatch=False,
                    reply="Scoring crowded hubs for a split preview.",
                ),
            ],
        ),
        "reorganize this hub",
        False,
    )
    planned = invoke_turn_graph(
        text="reorganize this hub",
        context_json={
            "project_id": pid,
            "active_project_id": pid,
            "custom_fields": {},
        },
        project_id=pid,
        thread_id="reorg-sync",
        turn_id="turn_reorg_sync",
    )
    queue = planned.get("work_queue") or []
    assert len(queue) == 1
    assert queue[0].get("execution") == "sync"

    with patch(
        "app.agents.workers.reorg._propose_reorg",
        return_value={
            "reply": "Reorg preview is ready—confirm with approve_reorg when you want to apply it.",
            "approval_id": "approval_preview",
            "approval_type": "reorg",
            "graph_write": False,
        },
    ):
        state = dispatch_tasks(planned)

    assert state.get("reorg_sync_results")
    assert not state.get("sync_graph_write")


@patch("app.agents.turn.graph.resolve_turn_route")
def test_reorg_mutable_runs_as_background_job(mock_route, store, project_scoped):
    pid = project_scoped.id
    mock_route.return_value = (
        SupervisorPlan(
            reply=None,
            tasks=[
                RouteTask(
                    worker="reorg",
                    intent="create_mutable",
                    dispatch=True,
                    title="Quick note",
                    content="Remember to compare methods.",
                ),
                RouteTask(
                    worker="conversation",
                    intent="conversation",
                    dispatch=False,
                    reply="Adding that note to the graph.",
                ),
            ],
        ),
        "add a note",
        False,
    )
    planned = invoke_turn_graph(
        text="add a note",
        context_json={
            "project_id": pid,
            "active_project_id": pid,
            "custom_fields": {},
        },
        project_id=pid,
        thread_id="reorg-bg",
        turn_id="turn_reorg_bg",
    )
    queue = planned.get("work_queue") or []
    assert len(queue) == 1
    assert queue[0].get("kind") == "dispatch"
    assert queue[0].get("execution") != "sync"

    state = dispatch_tasks(planned)
    assert state.get("job_ids")
    assert not state.get("reorg_sync_results")
    assert not state.get("sync_graph_write")
