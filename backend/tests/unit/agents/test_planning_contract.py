from app.agents.routing.planning_contract import enrich_planning_contract
from app.agents.routing.supervisor_context import prepare_supervisor_fields
from app.agents.turn.context import TurnContext
from app.models import Node, NodeKind, new_id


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


def test_prepare_supervisor_fields_includes_staging_protocol(store, project):
    root = Node(
        _id=new_id("root"),
        title="Staging paper",
        description="",
        node_kind=NodeKind.ROOT,
        project_id=project.id,
    )
    store.upsert_node(root)
    root_id = root.id
    turn: TurnContext = {
        "custom_fields": {
            "raw_text": "Excerpt about methods and results for staging.",
        },
        "selected_node_ids": [root_id],
        "resolved_refs": {"node_ids": [root_id]},
    }
    turn_id = id(turn)
    prepare_supervisor_fields(turn, project, store=store)
    assert id(turn) == turn_id
    protocol = (turn.get("planning_contract") or {}).get("intradoc_staging_protocol")
    assert protocol is not None
    assert protocol["worker"] == "intradoc"
    assert protocol["root_id"] == root_id
