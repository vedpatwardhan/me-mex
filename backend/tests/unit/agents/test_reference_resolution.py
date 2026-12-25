from app.agents.routing.reference_resolution import (
    NO_MATCH_PROXY,
    ResolutionMenuRow,
    proxy_to_node_id,
)
from app.db import ToolContext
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
