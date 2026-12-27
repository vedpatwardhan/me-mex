"""Gist worker create/update/delete with stub chains (no live LLM)."""

from app.agents import workers
from tests.colab_markers import LLM

pytestmark = LLM
from app.db import ToolContext
from app.llm.schemas import WorkerRoute
from app.tools import gist


def test_create_gist_title_body_uses_finalize(stub_chains, store, project, monkeypatch):
    def _no_fetch(*_a, **_k):
        raise AssertionError("title_body create must not fetch")

    monkeypatch.setattr(
        "app.ingest.gist_pipeline.fetch_tool.fetch_normalized_text",
        _no_fetch,
    )
    ctx = ToolContext(project_id=project.id, thread_id="gist-create-tb", store=store)
    out = workers.gist_worker(
        ctx,
        "Commit gist",
        {
            "supervisor_decision": WorkerRoute(
                worker="gist",
                intent="create_gist",
                dispatch=True,
                gist_ingest_mode="title_body",
                title="My Paper",
                content="User gist body.",
            ).model_dump(),
            "custom_fields": {},
        },
    )
    assert out["graph_write"] is True
    root_id = out["result"]["root_id"]
    node = store.get_node(root_id)
    assert node.title == "My Paper"
    assert "User gist body" in (node.description or "")


def test_update_gist_requires_root_id(stub_chains, store, project):
    ctx = ToolContext(project_id=project.id, thread_id="gist-upd-missing", store=store)
    out = workers.gist_worker(
        ctx,
        "update",
        {
            "supervisor_decision": WorkerRoute(
                worker="gist",
                intent="update_gist",
                dispatch=True,
            ).model_dump(),
            "custom_fields": {},
        },
    )
    assert out["error"] is True
    assert out["graph_write"] is False


def test_delete_gist_removes_root(stub_chains, store, project):
    ctx = ToolContext(project_id=project.id, thread_id="gist-del", store=store)
    created = gist.create_or_update_root_gist(ctx, title="R", gist="g")
    out = workers.gist_worker(
        ctx,
        "delete",
        {
            "supervisor_decision": WorkerRoute(
                worker="gist",
                intent="delete_gist",
                dispatch=True,
                root_id=created["root_id"],
            ).model_dump(),
            "custom_fields": {},
        },
    )
    assert out["graph_write"] is True
    from app.errors import NotFoundError

    try:
        store.get_node(created["root_id"])
        raised = False
    except NotFoundError:
        raised = True
    assert raised
