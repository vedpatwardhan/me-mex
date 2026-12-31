"""Post-supervisor route heuristics without invoking Colab."""

from app.agents.routing.supervisor_invoke import supervisor_plan_on_invoke_failure
from app.agents.routing.supervisor_prep import prepare_supervisor_fields
from app.llm.schemas import (
    INTENT_DESCRIPTIONS,
    INTENTS_BY_WORKER,
    format_worker_route_intent_guide,
)
from app.models import Node, NodeKind, Project
from app.prompts import load_prompt


def test_supervisor_invoke_failure_falls_back_to_conversation_only():
    plan = supervisor_plan_on_invoke_failure()
    assert plan.source_error == "supervisor_invoke_failed"
    assert plan.tasks == []


def test_intent_descriptions_cover_every_literal():
    for worker, intents in INTENTS_BY_WORKER.items():
        assert worker in INTENT_DESCRIPTIONS
        for intent in intents:
            assert intent in INTENT_DESCRIPTIONS[worker]
            assert INTENT_DESCRIPTIONS[worker][intent].strip()


def test_worker_route_prompt_covers_scope_and_tasks():
    guide = format_worker_route_intent_guide()
    prompt = load_prompt("worker_route", project_scope="x", intent_guide=guide)
    assert "project_scope_status" in prompt
    assert "`tasks`" in prompt
    assert "Chained ingest" in prompt
    assert "Explicit link" in prompt
    assert "Link placement" in prompt
    assert "Link modes" in prompt
    assert "Do not" in prompt and "target_ids" in prompt
    assert "Intradoc from pasted excerpt" in prompt
    assert "First project scope" in prompt
    assert "update_scope" in prompt
    assert "Invalid link blockers" in prompt
    assert "after_affinity_keys" in prompt
    assert "Pasted excerpt deep read" in prompt
    assert "Gist vs intradoc" in prompt
    assert "source_field" in prompt and "raw_text" in prompt
    assert "resolved_refs" in prompt
    assert "x" in prompt
    assert "scope_gate_active" in prompt
    assert "propose_reorg" in prompt
    assert INTENT_DESCRIPTIONS["gist"]["create_gist"] in prompt
    assert len(prompt) < 15000, len(prompt)


def test_prepare_supervisor_fields_scope_and_intradoc_hints(store, project):
    root_id = "root_paste"
    store.upsert_node(
        Node(
            _id=root_id,
            title="Paper",
            description="",
            node_kind=NodeKind.ROOT,
            project_id=project.id,
        )
    )
    empty = Project(_id=project.id, name="n", introduction="")
    turn: dict = {
        "custom_fields": {"raw_text": "pasted body"},
        "selected_node_ids": [root_id],
        "session_state": {},
    }
    prepare_supervisor_fields(turn, empty, store=store)
    contract = turn["planning_contract"]
    assert contract.get("scope_gate_active") is True
    assert contract.get("intradoc_raw_text_anchor") == {"root_id": root_id}
    assert "create_intradoc" in (contract.get("supervisor_plan_hint") or "")
