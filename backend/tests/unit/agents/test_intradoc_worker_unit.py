"""Intradoc worker create/update/delete with stub chains (no live LLM)."""

from app.agents import workers
from tests.colab_markers import LLM

pytestmark = LLM
from app.db import ToolContext
from app.llm.schemas import WorkerRoute
from app.models import NodeKind
from app.tools import gist


def test_create_intradoc_raw_text_commits_without_staging(stub_chains, store, project, monkeypatch):
    def _no_fetch(*_a, **_k):
        raise AssertionError("raw_text create must not fetch")

    monkeypatch.setattr(
        "app.ingest.pipeline.fetch_tool.fetch_normalized_text",
        _no_fetch,
    )
    ctx = ToolContext(project_id=project.id, thread_id="intradoc-create-rt", store=store)
    root = gist.create_or_update_root_gist(ctx, title="Paper", gist="g")
    out = workers.intradoc_worker(
        ctx,
        "Deep read",
        {
            "supervisor_decision": WorkerRoute(
                worker="intradoc",
                intent="create_intradoc",
                dispatch=True,
                intradoc_ingest_mode="raw_text",
                root_id=root["root_id"],
            ).model_dump(),
            "custom_fields": {"raw_text": "Section one about methods.\n\nSection two results."},
        },
    )
    assert out["graph_write"] is True
    assert "staging_key" not in out
    children = [
        n
        for n in store.list_nodes(project.id)
        if n.node_kind == NodeKind.CONCEPT_I and n.parent_root_id == root["root_id"]
    ]
    assert len(children) >= 1


def test_update_intradoc_uses_revise_chain(stub_chains, store, project):
    ctx = ToolContext(project_id=project.id, thread_id="intradoc-upd", store=store)
    root = gist.create_or_update_root_gist(ctx, title="Paper", gist="g")
    create_out = workers.intradoc_worker(
        ctx,
        "read",
        {
            "supervisor_decision": WorkerRoute(
                worker="intradoc",
                intent="create_intradoc",
                dispatch=True,
                intradoc_ingest_mode="raw_text",
                root_id=root["root_id"],
            ).model_dump(),
            "custom_fields": {"raw_text": "Alpha beta gamma detail."},
        },
    )
    assert create_out["graph_write"] is True
    concept_id = create_out["result"]["concept_ids"][0]
    out = workers.intradoc_worker(
        ctx,
        "Revise concept",
        {
            "supervisor_decision": WorkerRoute(
                worker="intradoc",
                intent="update_intradoc",
                dispatch=True,
                target_id=concept_id,
                content="Updated concept body.",
            ).model_dump(),
            "custom_fields": {},
        },
    )
    assert out["graph_write"] is True
    node = store.get_node(concept_id)
    assert node.description == "Updated concept body."


def test_delete_intradoc_removes_concepts(stub_chains, store, project):
    ctx = ToolContext(project_id=project.id, thread_id="intradoc-del", store=store)
    root = gist.create_or_update_root_gist(ctx, title="Paper", gist="g")
    workers.intradoc_worker(
        ctx,
        "read",
        {
            "supervisor_decision": WorkerRoute(
                worker="intradoc",
                intent="create_intradoc",
                dispatch=True,
                intradoc_ingest_mode="raw_text",
                root_id=root["root_id"],
            ).model_dump(),
            "custom_fields": {"raw_text": "One two three four five six seven."},
        },
    )
    out = workers.intradoc_worker(
        ctx,
        "delete all",
        {
            "supervisor_decision": WorkerRoute(
                worker="intradoc",
                intent="delete_intradoc",
                dispatch=True,
                root_id=root["root_id"],
            ).model_dump(),
            "custom_fields": {},
        },
    )
    assert out["graph_write"] is True
    children = [n for n in store.list_nodes(project.id) if n.node_kind == NodeKind.CONCEPT_I]
    assert children == []
