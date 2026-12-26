from app.agents.routing.turn_dispatch import resolve_turn_route


def test_promote_todo_id_skips_supervisor(store):
    project = store.create_project(name="promote-route-test")
    decision, _effective, _scope_blocked = resolve_turn_route(
        store=store,
        project_id=project.id,
        thread_id="promote-route",
        text="promote the todo to a concept",
        turn_context={"custom_fields": {"promote_todo_id": "todo_test_id"}},
    )
    assert decision.worker == "scratch"
    assert decision.intent == "promote_todo"
    assert decision.dispatch is True
    assert decision.target_id == "todo_test_id"
