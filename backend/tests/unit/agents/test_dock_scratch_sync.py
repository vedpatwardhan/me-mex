from app.agents.dock.dock_graph import invoke_dock_turn_graph
from app.db import ToolContext
from app.tools import gist


def test_invoke_dock_promotes_todo_sync(store, project_scoped):
    pid = project_scoped.id
    ctx = gist.create_todo(
        ToolContext(project_id=pid, thread_id="scratch-sync", store=store),
        title="Read ERA paper",
        body="",
    )
    todo_id = ctx["node_id"]
    state = invoke_dock_turn_graph(
        text="promote the todo to a concept",
        context_json={
            "project_id": pid,
            "active_project_id": pid,
            "custom_fields": {"promote_todo_id": todo_id},
        },
        project_id=pid,
        thread_id="scratch-sync-promote",
        turn_id="turn_scratch_promote",
    )
    assert state.get("sync_graph_write") is True
    assert state.get("scratch_results")
    from app.models import NodeKind

    assert store.get_node(todo_id).node_kind == NodeKind.CONCEPT_M
