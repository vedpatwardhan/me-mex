from app.agents.dock.turn_context import apply_resolved_refs_to_context, build_turn_context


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


def test_apply_resolved_refs_merges_selected():
    base = {"selected_node_ids": ["a"], "routing_memory": {}}
    refs = {"node_ids": ["b"], "by_name": {"Hub": "b"}, "ui_selected": [], "routing_memory": {}}
    merged = apply_resolved_refs_to_context(base, refs)
    assert merged["selected_node_ids"] == ["a", "b"]
    assert merged["resolved_name_rows"][0]["node_id"] == "b"
