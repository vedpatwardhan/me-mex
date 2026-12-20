from app.agents.routing.planning_contract import enrich_planning_contract
from app.agents.workers import build_supervisor_routing_context
from app.models import Project


def test_enrich_planning_contract_gist_link_example():
    hints = {
        "url_field_rows": [{"field": "paper", "reference": "https://arxiv.org/pdf/2610.38568"}],
        "link_target_rows": [{"id": "genesis_p", "title": "Genesis", "node_kind": "CONCEPT_M"}],
    }
    base = {
        "url_field_count": 1,
        "link_target_ids": ["genesis_p"],
        "prefer_dispatch_tasks_for_source_and_link": True,
    }
    out = enrich_planning_contract(
        planning_contract=base,
        hints=hints,
        custom_fields={"paper": "https://arxiv.org/pdf/2610.38568"},
        project_scope_status="committed",
    )
    tasks = out.get("example_dispatch_tasks") or []
    assert len(tasks) == 2
    assert tasks[0]["worker"] == "gist"
    assert tasks[1]["worker"] == "link"
    assert tasks[1]["defer"] is True
    assert tasks[1]["after_affinity_keys"] == ["gist"]


def test_build_supervisor_routing_context_includes_staging_protocol():
    project = Project(_id="p", name="n", introduction="Committed scope.")
    ctx = {
        "custom_fields": {
            "raw_text": "Excerpt about methods and results for staging.",
        },
        "selected_node_ids": ["root_abc"],
        "graph_candidates": [
            {"id": "root_abc", "node_kind": "ROOT", "title": "Paper A"},
        ],
    }
    routing_context, _hints = build_supervisor_routing_context(ctx, project)
    protocol = (routing_context.get("planning_contract") or {}).get("intradoc_staging_protocol")
    assert protocol is not None
    assert protocol["worker"] == "intradoc"
    assert protocol["root_id"] == "root_abc"
