import pytest
from app.agents.routing.graph_reference_resolver import resolve_graph_references
from app.agents.session import session_plane
from app.db import ToolContext
from app.models import Node, NodeKind, new_id
from app.services.checkpoints import JsonCheckpointStore
from app.tools import gist


@pytest.mark.dock_turn_plane
def test_session_resolved_refs_persist_within_transcript_window(
    store, project, tmpdir_checkpoint, monkeypatch
):
    monkeypatch.setattr(session_plane, "_checkpoint", JsonCheckpointStore(str(tmpdir_checkpoint)))
    thread_id = "session-refs-window"
    turn_a = "turn_aaa"
    turn_b = "turn_bbb"

    with session_plane._update_checkpoint(thread_id) as state:
        state["transcript"] = [
            {"role": "user", "text": "first", "turn_id": turn_a},
            {"role": "assistant", "text": "ok", "turn_id": turn_a},
        ]

    ctx = ToolContext(project_id=project.id, thread_id=thread_id, store=store)
    paper = Node(
        _id=new_id("root"),
        title="UniquePaperTitleXYZ",
        description="",
        node_kind=NodeKind.ROOT,
        project_id=project.id,
    )
    store.upsert_node(paper)
    gist.create_or_update_root_gist(ctx, title="Genesis", gist="g")

    refs_a = resolve_graph_references(
        store=store,
        project_id=project.id,
        routing_context={"routing_hints": {}, "custom_fields": {}},
        extra_names=["UniquePaperTitleXYZ"],
        thread_id=thread_id,
        turn_id=turn_a,
    )
    session_plane.flush_turn_ref_ledger(
        thread_id, turn_a, refs_a, store=store, project_id=project.id
    )

    with session_plane._update_checkpoint(thread_id) as state:
        state["transcript"] = [
            {"role": "user", "text": "second", "turn_id": turn_b},
        ]

    refs = resolve_graph_references(
        store=store,
        project_id=project.id,
        routing_context={"routing_hints": {}, "custom_fields": {}},
        extra_names=[],
        thread_id=thread_id,
        turn_id=turn_b,
    )

    assert "UniquePaperTitleXYZ" not in refs["by_name"]
    assert paper.id not in refs["node_ids"]


@pytest.mark.dock_turn_plane
def test_session_resolved_refs_merge_across_turns_in_window(
    store, project, tmpdir_checkpoint, monkeypatch
):
    monkeypatch.setattr(session_plane, "_checkpoint", JsonCheckpointStore(str(tmpdir_checkpoint)))
    thread_id = "session-refs-merge"
    turn_a = "turn_first"
    turn_b = "turn_second"

    with session_plane._update_checkpoint(thread_id) as state:
        state["transcript"] = [{"role": "user", "text": "a", "turn_id": turn_a}]

    ctx = ToolContext(project_id=project.id, thread_id=thread_id, store=store)
    paper = Node(
        _id=new_id("root"),
        title="PaperAlphaSession",
        description="",
        node_kind=NodeKind.ROOT,
        project_id=project.id,
    )
    store.upsert_node(paper)
    gist.create_or_update_root_gist(ctx, title="Genesis", gist="g")

    refs_a = resolve_graph_references(
        store=store,
        project_id=project.id,
        routing_context={"routing_hints": {}, "custom_fields": {}},
        extra_names=["PaperAlphaSession"],
        thread_id=thread_id,
        turn_id=turn_a,
    )
    session_plane.flush_turn_ref_ledger(
        thread_id, turn_a, refs_a, store=store, project_id=project.id
    )

    with session_plane._update_checkpoint(thread_id) as state:
        state["transcript"] = [
            {"role": "user", "text": "a", "turn_id": turn_a},
            {"role": "user", "text": "b", "turn_id": turn_b},
        ]

    refs = resolve_graph_references(
        store=store,
        project_id=project.id,
        routing_context={"routing_hints": {}, "custom_fields": {}},
        extra_names=[],
        thread_id=thread_id,
        turn_id=turn_b,
    )

    assert refs["by_name"]["PaperAlphaSession"] == paper.id
