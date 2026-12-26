from app.agents.routing.supervisor_prep import prepare_supervisor_fields
from app.agents.turn.context import TurnContext, attach_link_targets_in_place
from app.models import Node, NodeKind, new_id


def test_prepare_supervisor_fields_slim_contract(store, project):
    root = Node(
        _id=new_id("root"),
        title="Staging paper",
        description="",
        node_kind=NodeKind.ROOT,
        project_id=project.id,
    )
    store.upsert_node(root)
    turn: TurnContext = {
        "custom_fields": {"paper": "https://example.org/a.pdf"},
        "selected_node_ids": [root.id],
        "resolved_refs": {"node_ids": [root.id]},
    }
    attach_link_targets_in_place(turn, store=store, project_id=project.id)
    prepare_supervisor_fields(turn, project)
    contract = turn.get("planning_contract") or {}
    assert contract.get("url_field_count") == 1
    assert "multi_url_requires_dispatch_tasks" not in contract
    assert "example_dispatch_tasks" not in contract
