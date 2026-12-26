from unittest.mock import patch

from app.agents.turn.graph import invoke_turn_graph
from app.llm.schemas import RouteTask, SupervisorPlan


@patch("app.agents.turn.graph.resolve_turn_route")
def test_invoke_turn_graph_single_supervisor_pass(mock_route, store, project_scoped):
    project_id = project_scoped.id
    thread_id = "dock-routing-thread"
    mock_route.return_value = (
        SupervisorPlan(reply="hi", tasks=[]),
        "hello",
        False,
    )
    final = invoke_turn_graph(
        text="hello",
        context_json={"active_project_id": project_id},
        project_id=project_id,
        thread_id=thread_id,
        turn_id="turn-test-1",
    )
    assert final["supervisor_pass"] == 1
    assert "graph_candidates" not in final["turn_context"]
    assert final["turn_context"].get("resolved_refs") is not None
    assert mock_route.call_count == 1


@patch("app.agents.turn.graph.resolve_turn_route")
def test_invoke_turn_graph_resolve_before_supervisor(mock_route, store, project_scoped):
    """Supervisor runs once after resolve_references; no second pass for unresolved_names."""
    project_id = project_scoped.id
    mock_route.return_value = (
        SupervisorPlan(
            reply=None,
            tasks=[
                RouteTask(
                    worker="conversation",
                    intent="conversation",
                    dispatch=False,
                    reply="Happy to help with linking Genesis.",
                ),
            ],
        ),
        "link genesis",
        False,
    )
    final = invoke_turn_graph(
        text="link genesis",
        context_json={"active_project_id": project_id},
        project_id=project_id,
        thread_id="dock-routing-thread-2",
        turn_id="turn-test-2",
    )
    assert final["supervisor_pass"] == 1
    assert mock_route.call_count == 1
