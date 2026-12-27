from app.db import ToolContext
from app.models import NodeKind
from app.tools import gist, reorg


def test_create_root_gist(store, project):
    ctx = ToolContext(project_id=project.id, thread_id="t1", store=store)
    out = gist.create_or_update_root_gist(ctx, title="Paper A", gist="Two line gist.")
    node = store.get_node(out["root_id"])
    assert node.node_kind == NodeKind.ROOT
    assert node.description == "Two line gist."


def test_promote_todo(store, project):
    ctx = ToolContext(project_id=project.id, thread_id="t1", store=store)
    todo = reorg.create_mutable_node(ctx, node_kind="TODO", title="Follow up", body="read more")
    reorg.promote_todo_to_concept_m(ctx, todo_id=todo["node_id"])
    node = store.get_node(todo["node_id"])
    assert node.node_kind == NodeKind.CONCEPT_M
