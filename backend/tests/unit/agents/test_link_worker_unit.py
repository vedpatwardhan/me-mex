"""Link worker create/delete with materialized routes (no live LLM)."""

from app.agents import workers
from app.db import ToolContext
from app.llm.schemas import WorkerRoute
from app.tools import gist, link


def test_create_link_uses_materialized_root_and_targets(store, project):
    ctx = ToolContext(project_id=project.id, thread_id="link-create", store=store)
    root = gist.create_or_update_root_gist(ctx, title="Paper", gist="g")
    hub = gist.create_or_update_root_gist(ctx, title="Hub", gist="h")
    out = workers.link_worker(
        ctx,
        {
            "supervisor_decision": WorkerRoute(
                worker="link",
                intent="create_link",
                dispatch=True,
                root_id=root["root_id"],
                target_ids=[hub["root_id"]],
            ).model_dump(),
            "custom_fields": {},
        },
    )
    assert out["graph_write"] is True
    assert hub["root_id"] in store.neighbors(root["root_id"])


def test_delete_link_uses_materialized_edge_id(store, project):
    ctx = ToolContext(project_id=project.id, thread_id="link-del", store=store)
    root = gist.create_or_update_root_gist(ctx, title="R", gist="g")
    hub = gist.create_or_update_root_gist(ctx, title="Hub", gist="h")
    edge = link.create_root_insight_edges(ctx, root_id=root["root_id"], target_ids=[hub["root_id"]])
    out = workers.link_worker(
        ctx,
        {
            "supervisor_decision": WorkerRoute(
                worker="link",
                intent="delete_link",
                dispatch=True,
                target_id=edge["edge_ids"][0],
            ).model_dump(),
            "custom_fields": {},
        },
    )
    assert out["graph_write"] is True
    assert hub["root_id"] not in store.neighbors(root["root_id"])
