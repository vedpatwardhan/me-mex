from app.agents.turn.context import apply_resolved_refs_to_context, build_turn_context


def test_build_turn_context_normalizes_query_node_id(store, project):
    ctx, _ = build_turn_context(
        store=store,
        project_id=project.id,
        thread_id="thread-ctx-q",
        ctx_json={"custom_fields": {"query_node_id": "node_legacy"}},
    )
    assert "node_legacy" in ctx["selected_node_ids"]


def test_build_turn_context_merges_fields(store, project):
    ctx, briefing = build_turn_context(
        store=store,
        project_id=project.id,
        thread_id="thread-ctx-1",
        ctx_json={"custom_fields": {"paper": "https://example.com/a.pdf"}},
    )
    assert "graph_candidates" in ctx
    assert ctx["custom_fields"].get("paper") == "https://example.com/a.pdf"
    assert "session_state" in ctx
    assert briefing is not None


def test_apply_resolved_refs_merges_selected(store, project):
    base = {"selected_node_ids": ["a"], "routing_hints": {}}
    refs = {"node_ids": ["b"], "by_name": {"Hub": "b"}, "ui_selected": [], "routing_hints": {}}
    merged = apply_resolved_refs_to_context(base, refs, store=store, project_id=project.id)
    assert merged["selected_node_ids"] == ["a", "b"]
    assert merged["resolved_name_rows"][0]["node_id"] == "b"


def test_apply_resolved_refs_backfills_graph_candidates(store, project):
    from app.models import Node, NodeKind, new_id

    root = Node(
        _id=new_id("root"),
        title="Backfill Paper",
        description="",
        node_kind=NodeKind.ROOT,
        project_id=project.id,
    )
    store.upsert_node(root)
    base = {
        "graph_candidates": [
            {"id": project.genesis_node_id, "title": "Genesis", "node_kind": "CONCEPT_M"}
        ]
    }
    refs = {
        "node_ids": [root.id],
        "by_name": {},
        "ui_selected": [],
        "routing_hints": {},
    }
    merged = apply_resolved_refs_to_context(
        base,
        refs,
        store=store,
        project_id=project.id,
    )
    ids = [row["id"] for row in merged["graph_candidates"]]
    assert root.id in ids
