from app.agents.routing.referenced_nodes import referenced_node_row_map
from app.models import Node, NodeKind, new_id


def test_referenced_node_row_map_store_lookup(store, project):
    root = Node(
        _id=new_id("root"),
        title="Referenced Paper",
        description="",
        node_kind=NodeKind.ROOT,
        project_id=project.id,
    )
    store.upsert_node(root)
    turn = {"resolved_refs": {"node_ids": [root.id]}}
    rows = referenced_node_row_map(store, project.id, turn)
    assert rows[root.id]["node_kind"] == "ROOT"
    assert rows[root.id]["title"] == "Referenced Paper"
