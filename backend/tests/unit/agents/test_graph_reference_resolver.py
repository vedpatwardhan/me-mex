import pytest
from app.agents.routing import graph_reference_resolver
from app.agents.routing.graph_reference_resolver import resolve_graph_references
from app.agents.session import session_plane
from app.db import ToolContext
from app.models import Node, NodeKind, new_id
from app.services.checkpoints import JsonCheckpointStore
from app.tools import gist
from tests.support.ref_resolve_doubles import (
    rerank_bind_title_to_id,
    structure_with_title_bind_minus_one,
)


def test_resolve_ui_selected_and_session_ledger(store, project, tmpdir_checkpoint, monkeypatch):
    monkeypatch.setattr(session_plane, "_checkpoint", JsonCheckpointStore(str(tmpdir_checkpoint)))
    thread_id = "resolver-ui-session"
    turn_id = "turn_one"
    with session_plane._update_checkpoint(thread_id) as state:
        state["transcript"] = [{"role": "user", "text": "hi", "turn_id": turn_id}]

    ctx = ToolContext(project_id=project.id, thread_id=thread_id, store=store)
    root = gist.create_or_update_root_gist(ctx, title="Genesis", gist="g")
    child = Node(
        _id=new_id("root"),
        title="Paper Alpha",
        description="alpha desc",
        node_kind=NodeKind.ROOT,
        project_id=project.id,
    )
    store.upsert_node(child)
    session_plane.record_ref_node_entries(
        thread_id,
        turn_id=turn_id,
        nodes=[{"id": root["root_id"], "title": "Genesis"}],
    )

    refs = resolve_graph_references(
        store=store,
        project_id=project.id,
        routing_context={
            "selected_node_ids": [child.id],
            "routing_hints": {},
            "custom_fields": {},
        },
        thread_id=thread_id,
        turn_id=turn_id,
    )
    assert child.id in refs["node_ids"]
    assert root["root_id"] in refs["node_ids"]
    assert refs["ui_selected"] == [child.id]


@pytest.mark.dock_turn_plane
@pytest.mark.xdist_group(name="ref_resolve_unit")
def test_resolve_utterance_rerank_bind(store, project, tmpdir_checkpoint, monkeypatch):
    monkeypatch.setattr(session_plane, "_checkpoint", JsonCheckpointStore(str(tmpdir_checkpoint)))
    thread_id = "resolver-rerank-bind"
    ctx = ToolContext(project_id=project.id, thread_id=thread_id, store=store)
    gist.create_or_update_root_gist(ctx, title="Genesis", gist="g")
    paper = Node(
        _id=new_id("root"),
        title="UniquePaperTitleXYZ",
        description="",
        node_kind=NodeKind.ROOT,
        project_id=project.id,
    )
    store.upsert_node(paper)
    title = paper.title

    monkeypatch.setattr(
        graph_reference_resolver,
        "structure_references",
        structure_with_title_bind_minus_one(title),
    )
    monkeypatch.setattr(
        graph_reference_resolver,
        "rerank_bind_name",
        rerank_bind_title_to_id(title, paper.id),
    )

    refs = resolve_graph_references(
        store=store,
        project_id=project.id,
        routing_context={"routing_hints": {}, "custom_fields": {}},
        utterance=f"please summarize {title}",
        thread_id=thread_id,
        turn_id="turn1",
    )
    assert refs["bindings_this_turn"].get(title) == paper.id
    assert refs["by_name"].get(title) == paper.id


@pytest.mark.dock_turn_plane
def test_graph_write_updates_ref_node_ids(store, project, tmpdir_checkpoint, monkeypatch):
    monkeypatch.setattr(session_plane, "_checkpoint", JsonCheckpointStore(str(tmpdir_checkpoint)))
    thread_id = "graph-write-refs"
    with session_plane._update_checkpoint(thread_id) as state:
        state["transcript"] = [{"role": "user", "text": "gist", "turn_id": "t1"}]

    paper = Node(
        _id="root_abc123",
        title="Committed Paper",
        description="",
        node_kind=NodeKind.ROOT,
        project_id=project.id,
    )
    store.upsert_node(paper)
    session_plane.record_recent_graph_change(
        store=store,
        project_id=project.id,
        thread_id=thread_id,
        operation="gist",
        payload={},
        result={"root_id": "root_abc123", "result": {"root_id": "root_abc123"}},
        turn_id="t1",
    )

    ids = session_plane.load_ref_node_ids(thread_id)
    assert "root_abc123" in ids
