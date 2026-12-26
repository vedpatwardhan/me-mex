from app.agents.routing.dispatch_context import apply_dispatch_root, dispatch_root_id


def test_dispatch_root_id_from_decision(store, project):
    ctx = {
        "supervisor_decision": {"root_id": "root_x"},
        "custom_fields": {"root_id": "ignored"},
    }
    assert dispatch_root_id(ctx, store=store, project_id=project.id) == "root_x"


def test_dispatch_root_id_single_selected_root(store, project):
    ctx = {
        "selected_node_ids": ["root_a", "hub_b"],
        "referenced_nodes": [
            {"id": "root_a", "node_kind": "ROOT"},
            {"id": "hub_b", "node_kind": "CONCEPT_M"},
        ],
    }
    assert dispatch_root_id(ctx, store=store, project_id=project.id) == "root_a"


def test_apply_dispatch_root_updates_selection():
    merged = apply_dispatch_root({"supervisor_decision": {}}, "root_9")
    assert merged["supervisor_decision"]["root_id"] == "root_9"
    assert merged["selected_node_ids"] == ["root_9"]
    assert merged["resolved_refs"]["node_ids"] == ["root_9"]
    assert merged["pinned_root_id"] == "root_9"
