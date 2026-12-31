from app.agents.routing.reference_resolution import (
    NO_MATCH_PROXY,
    ResolutionMenuRow,
    proxy_to_node_id,
    rerank_bind_name,
)
from app.config import settings
from app.db import ToolContext
from app.models import Edge, Node, NodeKind, new_id
from app.services.decision_scorer import ScorerNode
from app.tools import gist
from tests.support.llm_doubles import structure_references_heuristic


def test_proxy_to_node_id_and_no_match():
    menu = [
        ResolutionMenuRow(proxy=1, node_id="a", title="A", node_kind="ROOT"),
        ResolutionMenuRow(proxy=2, node_id="b", title="B", node_kind="CONCEPT_M"),
    ]
    assert proxy_to_node_id(menu, 1) == "a"
    assert proxy_to_node_id(menu, NO_MATCH_PROXY) is None
    assert proxy_to_node_id(menu, 99) is None


def test_structure_heuristic_deixis_no_match_without_current_tag(store, project):
    ctx = ToolContext(project_id=project.id, thread_id="t", store=store)
    root = gist.create_or_update_root_gist(ctx, title="Genesis", gist="g")
    menu = [
        ResolutionMenuRow(
            proxy=1,
            node_id=root["root_id"],
            title="Genesis",
            node_kind="CONCEPT_M",
            tags=["genesis"],
        ),
    ]
    result = structure_references_heuristic(
        "connect it to Genesis",
        menu,
        ledger_by_name={},
        routing_hints={},
    )
    proxies = [r.proxy for r in result.references]
    assert NO_MATCH_PROXY in proxies


class _TargetFrontierScorer:
    """High score only when ``target_id`` is in the batch; otherwise sub-threshold uniform."""

    def __init__(self, target_id: str):
        self.target_id = target_id
        self.calls = 0

    def score(self, query: ScorerNode, frontier: list[ScorerNode]) -> dict[str, float]:
        self.calls += 1
        ids = {n.id for n in frontier}
        if self.target_id in ids:
            return {n.id: (0.9 if n.id == self.target_id else 0.01) for n in frontier}
        # Sub-threshold absolutes (do not softmax to 1.0 on a singleton batch).
        return {n.id: 0.1 for n in frontier}


def _linear_chain(store, project_id: str, n: int = 4) -> list[str]:
    ids: list[str] = []
    for i in range(n):
        node = Node(
            _id=new_id("root"),
            title=f"ChainNode{i}",
            description=f"node {i}",
            node_kind=NodeKind.ROOT,
            project_id=project_id,
        )
        store.upsert_node(node)
        ids.append(node.id)
    for i in range(len(ids) - 1):
        store.add_edge(
            Edge(
                _id=new_id("edge"),
                source_id=ids[i],
                target_id=ids[i + 1],
                project_id=project_id,
            )
        )
    return ids


def test_rerank_bind_reaches_target_via_bfs(store, project, monkeypatch):
    chain = _linear_chain(store, project.id)
    target_id = chain[-1]
    mention = "UniqueBindMentionXYZ"
    target = store.get_node(target_id)
    target.title = mention
    store.upsert_node(target)
    scorer = _TargetFrontierScorer(target_id)
    monkeypatch.setattr(
        "app.agents.routing.reference_resolution.get_decision_scorer",
        lambda: scorer,
    )
    monkeypatch.setattr(settings, "RESOLUTION_BIND_MAX_DEPTH", 5)
    monkeypatch.setattr(settings, "RESOLUTION_BIND_TOP_K", 1)
    monkeypatch.setattr(settings, "RESOLUTION_BIND_MAX_NODES_SCORED", 200)

    bound = rerank_bind_name(
        store,
        project.id,
        mention,
        [chain[0]],
        genesis_id=None,
    )
    assert bound == target_id
    assert scorer.calls > 1


def test_rerank_bind_max_depth_zero_does_not_reach_distant_target(store, project, monkeypatch):
    chain = _linear_chain(store, project.id)
    target_id = chain[-1]
    mention = "UniqueBindMentionXYZ"
    store.get_node(target_id).title = mention
    store.upsert_node(store.get_node(target_id))
    scorer = _TargetFrontierScorer(target_id)
    monkeypatch.setattr(
        "app.agents.routing.reference_resolution.get_decision_scorer",
        lambda: scorer,
    )
    monkeypatch.setattr(settings, "RESOLUTION_BIND_MAX_DEPTH", 0)
    monkeypatch.setattr(settings, "RESOLUTION_BIND_TOP_K", 1)
    monkeypatch.setattr(
        "app.agents.routing.reference_resolution._semantic_bind_seed_node_ids",
        lambda *args, **kwargs: [],
    )

    bound = rerank_bind_name(
        store,
        project.id,
        mention,
        [chain[0]],
        genesis_id=None,
    )
    assert bound is None
    assert scorer.calls == 1


def test_rerank_bind_stops_at_max_nodes_scored(store, project, monkeypatch):
    chain = _linear_chain(store, project.id)
    target_id = chain[-1]
    mention = "UniqueBindMentionXYZ"
    target = store.get_node(target_id)
    target.title = mention
    store.upsert_node(target)
    scorer = _TargetFrontierScorer(target_id)
    monkeypatch.setattr(
        "app.agents.routing.reference_resolution.get_decision_scorer",
        lambda: scorer,
    )
    monkeypatch.setattr(settings, "RESOLUTION_BIND_MAX_DEPTH", 10)
    monkeypatch.setattr(settings, "RESOLUTION_BIND_TOP_K", 1)
    monkeypatch.setattr(settings, "RESOLUTION_BIND_MAX_NODES_SCORED", 1)
    monkeypatch.setattr(
        "app.agents.routing.reference_resolution._semantic_bind_seed_node_ids",
        lambda *args, **kwargs: [],
    )

    bound = rerank_bind_name(
        store,
        project.id,
        mention,
        [chain[0]],
        genesis_id=None,
    )
    assert bound is None
    assert scorer.calls == 1
