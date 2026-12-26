from unittest.mock import patch

from app.agents.turn.graph import dispatch_tasks, invoke_turn_graph
from app.llm.schemas import RouteTask, SupervisorPlan


@patch("app.agents.turn.graph.resolve_turn_route")
def test_invoke_dock_runs_reorg_mutable_sync(mock_route, store, project_scoped):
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
        thread_id="reorg-sync",
        turn_id="turn_reorg_sync",
    )
    assert planned.get("work_queue")
    state = dispatch_tasks(planned)
    assert state.get("sync_graph_write") is True
    assert state.get("reorg_sync_results")
