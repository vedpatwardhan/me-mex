from app.agents.routing.turn_dispatch import resolve_turn_route
from app.llm.schemas import RouteTask, SupervisorPlan


def test_reorg_mutable_route_via_supervisor(monkeypatch, store, project_scoped):
    project = project_scoped

    def _fake_invoke(_text, _turn, **kwargs):
        return SupervisorPlan(
            reply=None,
            tasks=[
                RouteTask(
                    worker="reorg",
                    intent="update_mutable",
                    dispatch=True,
                    target_id="todo_test_id",
                ),
            ],
        )

    monkeypatch.setattr(
        "app.agents.workers.route.invoke_supervisor_route",
        _fake_invoke,
    )
    decision, _effective, _scope_blocked = resolve_turn_route(
        store=store,
        project_id=project.id,
        thread_id="promote-route",
        effective="promote the todo to a concept",
        turn_context={"custom_fields": {"promote_todo_id": "todo_test_id"}},
    )
    task = decision.tasks[0]
    assert task.worker == "reorg"
    assert task.intent == "update_mutable"
    assert task.dispatch is True
    assert task.target_id == "todo_test_id"
