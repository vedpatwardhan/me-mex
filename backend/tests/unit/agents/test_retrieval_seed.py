from unittest.mock import MagicMock, patch

from app.agents.workers import retrieval as retrieval_worker_mod
from app.db import ToolContext
from app.models import Node, NodeKind, Project


def test_retrieval_defaults_to_genesis_when_no_selection():
    genesis_id = "genesis_p1"
    child_id = "child_1"
    pid = "p1"
    project = Project(
        _id=pid,
        name="Test",
        introduction="",
        genesis_node_id=genesis_id,
    )
    genesis = Node(
        _id=genesis_id,
        title="Genesis",
        description="root",
        node_kind=NodeKind.ROOT,
        project_id=pid,
    )
    child = Node(
        _id=child_id,
        title="Child hub",
        description="",
        node_kind=NodeKind.CONCEPT_M,
        project_id=pid,
    )

    store = MagicMock()
    store.get_project.return_value = project

    def get_node(nid: str) -> Node:
        return genesis if nid == genesis_id else child

    store.get_node.side_effect = get_node
    store.neighbors.return_value = [child_id]

    ctx = ToolContext(store=store, project_id=pid, thread_id="t1")
    chains = MagicMock()
    chains.retrieval_summary.invoke.return_value = "ok"
    with (
        patch.object(retrieval_worker_mod, "get_decision_scorer") as mock_scorer,
        patch.object(retrieval_worker_mod, "get_chains", return_value=chains),
        patch.object(retrieval_worker_mod.link, "highlight_nodes", return_value={}),
    ):
        mock_scorer.return_value.score.return_value = {child_id: 0.9, genesis_id: 0.1}
        retrieval_worker_mod.retrieval_worker(ctx, "what relates?", context={})
    first_query = mock_scorer.return_value.score.call_args_list[0][0][0]
    assert first_query.id == "__retrieval_query__"
    assert "what relates?" in (first_query.description or "")


def test_retrieval_query_includes_session_summary():
    text = retrieval_worker_mod.retrieval_query_text(
        {
            "routing_hints": {"summary": "We discussed grasping policies."},
            "user_text": "what else connects?",
        },
        "what else connects?",
    )
    assert "grasping policies" in text
    assert "what else connects?" in text


def test_retrieval_seed_ids_ui_and_bindings_ignore_wider_selection(store, project):
    root = Node(
        _id="root_a",
        title="A",
        description="",
        node_kind=NodeKind.ROOT,
        project_id=project.id,
    )
    hub = Node(
        _id="hub_b",
        title="B",
        description="",
        node_kind=NodeKind.CONCEPT_M,
        project_id=project.id,
    )
    store.upsert_node(root)
    store.upsert_node(hub)
    context = {
        "selected_node_ids": [root.id, hub.id, "ledger_only"],
        "resolved_refs": {
            "ui_selected": [hub.id],
            "bindings_this_turn": {"Paper": root.id},
            "node_ids": [root.id, hub.id, "ledger_only"],
        },
    }
    seeds = retrieval_worker_mod.retrieval_seed_ids(context, store, project.id)
    assert seeds == [hub.id, root.id]


def test_retrieval_seed_ids_genesis_fallback(store, project):
    assert retrieval_worker_mod.retrieval_seed_ids({}, store, project.id) == [
        project.genesis_node_id
    ]


def test_retrieval_multi_seed_first_wave_scores_both():
    pid = "p_multi"
    seed_a = Node(
        _id="seed_a",
        title="Manipulation",
        description="",
        node_kind=NodeKind.CONCEPT_M,
        project_id=pid,
    )
    seed_b = Node(
        _id="seed_b",
        title="Policy",
        description="",
        node_kind=NodeKind.CONCEPT_M,
        project_id=pid,
    )
    store_neighbors = {
        seed_a.id: [seed_b.id],
        seed_b.id: [],
    }

    store = MagicMock()
    project_mock = MagicMock()
    project_mock.genesis_node_id = None
    project_mock.introduction = ""
    store.get_project.return_value = project_mock
    store.get_node.side_effect = lambda nid: {seed_a.id: seed_a, seed_b.id: seed_b}[nid]
    store.neighbors.side_effect = lambda nid: store_neighbors.get(nid, [])

    ctx = ToolContext(store=store, project_id=pid, thread_id="t1")
    scored_batches: list[list[str]] = []

    def fake_score(_query, front):
        scored_batches.append([n.id for n in front])
        return {n.id: 0.5 for n in front}

    chains = MagicMock()
    chains.retrieval_summary.invoke.return_value = "ok"
    context = {
        "resolved_refs": {
            "ui_selected": [seed_a.id],
            "bindings_this_turn": {"policy": seed_b.id},
        }
    }
    with (
        patch.object(retrieval_worker_mod, "get_decision_scorer") as mock_scorer,
        patch.object(retrieval_worker_mod, "get_chains", return_value=chains),
        patch.object(retrieval_worker_mod.link, "highlight_nodes", return_value={}),
        patch.object(retrieval_worker_mod.settings, "MAX_TRAVERSAL_DEPTH", 1),
    ):
        mock_scorer.return_value.score.side_effect = fake_score
        retrieval_worker_mod.retrieval_worker(ctx, "related topics?", context=context)

    assert scored_batches
    assert set(scored_batches[0]) == {seed_a.id, seed_b.id}
