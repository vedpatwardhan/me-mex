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


def test_propose_link_enqueues_placement_approval(store, project, monkeypatch):
    from app.models import Node, NodeKind, new_id
    from app.services.decision_scorer import ScorerNode

    ctx = ToolContext(project_id=project.id, thread_id="link-propose", store=store)
    root = gist.create_or_update_root_gist(ctx, title="Paper", gist="g")
    hub_id = new_id("hub")
    store.upsert_node(
        Node(
            _id=hub_id,
            title="RL Hub",
            description="mutable hub",
            node_kind=NodeKind.CONCEPT_M,
            project_id=project.id,
        )
    )

    class _Scorer:
        def score(self, query: ScorerNode, frontier: list[ScorerNode]) -> dict[str, float]:
            return {n.id: (0.95 if n.id == hub_id else 0.05) for n in frontier}

    monkeypatch.setattr(
        "app.agents.workers.link.get_decision_scorer",
        lambda: _Scorer(),
    )
    out = workers.link_worker(
        ctx,
        {
            "supervisor_decision": {
                "worker": "link",
                "intent": "propose_link",
                "dispatch": True,
                "root_id": root["root_id"],
            },
            "custom_fields": {},
        },
    )
    assert out["graph_write"] is False
    assert out["approval_type"] == "placement"
    assert out["approval_id"]
    pending = store.list_pending(project.id, "link-propose")
    assert len(pending) == 1
    assert pending[0].approval_type == "placement"
    assert pending[0].payload["root_id"] == root["root_id"]
    assert hub_id in [c[0] for c in pending[0].payload["candidates"]]


def test_placement_resume_commits_edge(store, project):
    from app.agents.hitl.approval_resume import resume_approval
    from app.tools import dock as dock_tools

    ctx = ToolContext(project_id=project.id, thread_id="placement-resume", store=store)
    root = gist.create_or_update_root_gist(ctx, title="Paper", gist="g")
    hub = gist.create_or_update_root_gist(ctx, title="Hub", gist="h")
    approval_id = dock_tools.enqueue_pending_approval(
        ctx,
        approval_type="placement",
        title="Connect?",
        payload={"root_id": root["root_id"], "candidates": [[hub["root_id"], 0.9]]},
    )
    result = resume_approval(
        store=store,
        project_id=project.id,
        thread_id="placement-resume",
        approval_id=approval_id,
        action="approve",
        context_json={"turn_id": "turn_test"},
    )
    assert result["graph_write"] is True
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
