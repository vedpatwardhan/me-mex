from unittest.mock import patch

from app.agents.dock.dock_graph import _after_supervisor, invoke_dock_turn_graph
from app.llm.schemas import WorkerRoute


def test_after_supervisor_loops_on_structured_names():
    state = {
        "supervisor_pass": 1,
        "supervisor_decision": WorkerRoute(
            worker="conversation",
            intent="conversation",
            dispatch=False,
            needs_reference_resolution=True,
            unresolved_names=["Hub Genesis"],
        ).model_dump(),
    }
    assert _after_supervisor(state) == "resolve_references"


def test_after_supervisor_stops_at_cap():
    state = {
        "supervisor_pass": 2,
        "supervisor_decision": WorkerRoute(
            worker="conversation",
            intent="conversation",
            dispatch=False,
            needs_reference_resolution=True,
            unresolved_names=["Hub Genesis"],
        ).model_dump(),
    }
    assert _after_supervisor(state) == "materialize_dispatches"


@patch("app.agents.dock.dock_graph.resolve_turn_route")
def test_invoke_dock_turn_graph_multi_pass(mock_route, store, project_scoped):
    project_id = project_scoped.id
    thread_id = "dock-routing-thread-2"

    calls: list[int] = []

    def _route(*_args, **_kwargs):
        calls.append(1)
        if len(calls) == 1:
            return (
                WorkerRoute(
                    worker="conversation",
                    intent="conversation",
                    dispatch=False,
                    needs_reference_resolution=True,
                    unresolved_names=["Genesis Hub"],
                ),
                "link genesis",
                False,
            )
        return (
            WorkerRoute(worker="conversation", intent="conversation", dispatch=False, reply="ok"),
            "link genesis",
            False,
        )

    mock_route.side_effect = _route
    final = invoke_dock_turn_graph(
        text="link genesis",
        context_json={"active_project_id": project_id},
        project_id=project_id,
        thread_id=thread_id,
        turn_id="turn-test-2",
    )
    assert final["supervisor_pass"] == 2
    assert mock_route.call_count == 2


@patch("app.agents.dock.dock_graph.resolve_turn_route")
def test_invoke_dock_turn_graph_single_pass(mock_route, store, project_scoped):
    project_id = project_scoped.id
    thread_id = "dock-routing-thread"
    mock_route.return_value = (
        WorkerRoute(worker="conversation", intent="conversation", dispatch=False, reply="hi"),
        "hello",
        False,
    )
    final = invoke_dock_turn_graph(
        text="hello",
        context_json={"active_project_id": project_id},
        project_id=project_id,
        thread_id=thread_id,
        turn_id="turn-test-1",
    )
    assert final["supervisor_pass"] == 1
    assert final["routing_context"]["graph_candidates"] is not None
    assert mock_route.call_count == 1
