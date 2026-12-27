from app.agents.routing.supervisor_prep import prepare_supervisor_fields
from app.agents.turn.context import TurnContext
from app.models import Node, NodeKind, new_id
from tests.support.supervisor_turn_context import apply_graph_reference_resolution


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
    apply_graph_reference_resolution(store, project.id, "planning-contract", turn, utterance="")
    prepare_supervisor_fields(turn, project, store=store)
    contract = turn.get("planning_contract") or {}
    assert contract.get("url_field_count") == 1
    genesis_id = store.get_project(project.id).genesis_node_id
    assert genesis_id in (turn.get("resolved_refs") or {}).get("node_ids") or []
    assert genesis_id in (contract.get("link_target_ids") or [])
    assert "multi_url_requires_dispatch_tasks" not in contract
    assert "example_dispatch_tasks" not in contract
