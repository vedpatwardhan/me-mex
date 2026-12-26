from app.agents import workers
from app.db import ToolContext
from app.llm.schemas import WorkerRoute
from app.tools import gist, link
from tests.colab_markers import LLM

pytestmark = LLM


def test_gist_update_reuses_root_id(store, project, monkeypatch):
    monkeypatch.setattr(
        workers.fetch_tool,
        "fetch_normalized_text",
        lambda _ctx, url: {"text": "body", "url": url, "status": "SUCCESS"},
    )
    ctx = ToolContext(project_id=project.id, thread_id="revise-gist", store=store)
    created = gist.create_or_update_root_gist(ctx, title="Paper A", gist="Original")
    out = workers.gist_worker(
        ctx,
        "Update the gist for paper A",
        {
            "supervisor_decision": WorkerRoute(
                worker="gist",
                intent="update_gist",
                dispatch=True,
                root_id=created["root_id"],
                content="Updated gist text.",
            ).model_dump(),
            "custom_fields": {},
        },
    )
    assert out["graph_write"] is True
    node = store.get_node(created["root_id"])
    assert node.description == "Updated gist text."


def test_link_unlink_removes_edge(store, project):
    ctx = ToolContext(project_id=project.id, thread_id="revise-link", store=store)
    root = gist.create_or_update_root_gist(ctx, title="R", gist="g")
    hub = gist.create_or_update_root_gist(ctx, title="Hub", gist="h")
    edge = link.create_root_insight_edges(ctx, root_id=root["root_id"], target_ids=[hub["root_id"]])
    edge_id = edge["edge_ids"][0]
    assert hub["root_id"] in store.neighbors(root["root_id"])
    out = workers.link_place_worker(
        ctx,
        {
            "supervisor_decision": {
                "intent": "delete_link",
                "target_id": edge_id,
                "root_id": root["root_id"],
            },
            "custom_fields": {},
        },
    )
    assert out["graph_write"] is True
    assert hub["root_id"] not in store.neighbors(root["root_id"])
