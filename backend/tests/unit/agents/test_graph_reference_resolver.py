from app.agents.routing.graph_reference_resolver import resolve_graph_references
from app.db import ToolContext
from app.models import Node, NodeKind, new_id
from app.tools import gist


def test_resolve_ui_selected_and_memory(store, project):
    ctx = ToolContext(project_id=project.id, thread_id="t", store=store)
    root = gist.create_or_update_root_gist(ctx, title="Genesis", gist="g")
    child = Node(
        _id=new_id("root"),
        title="Paper Alpha",
        description="alpha desc",
        node_kind=NodeKind.ROOT,
        project_id=project.id,
    )
    store.upsert_node(child)
    routing_context = {
        "selected_node_ids": [child.id],
        "routing_memory": {"focus_root": {"id": root["root_id"]}},
        "custom_fields": {},
    }
    refs = resolve_graph_references(
        store=store,
        project_id=project.id,
        routing_context=routing_context,
    )
    assert child.id in refs["node_ids"]
    assert root["root_id"] in refs["node_ids"]
    assert refs["ui_selected"] == [child.id]


def test_resolve_name_keyword_single_hit(store, project):
    ctx = ToolContext(project_id=project.id, thread_id="t", store=store)
    gist.create_or_update_root_gist(ctx, title="Genesis", gist="g")
    paper = Node(
        _id=new_id("root"),
        title="UniquePaperTitleXYZ",
        description="",
        node_kind=NodeKind.ROOT,
        project_id=project.id,
    )
    store.upsert_node(paper)
    refs = resolve_graph_references(
        store=store,
        project_id=project.id,
        routing_context={"routing_memory": {}, "custom_fields": {}},
        extra_names=["UniquePaperTitleXYZ"],
    )
    assert refs["by_name"]["UniquePaperTitleXYZ"] == paper.id
