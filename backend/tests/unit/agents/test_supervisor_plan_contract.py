from app.agents.supervisor_plan_contract import (
    plan_incomplete,
    routing_binding_hints,
    should_append_supervisor_reply,
    structural_pinned_root_single_target_link,
    supervisor_max_tokens,
)
from app.llm.schemas import DispatchTask, WorkerRoute


def test_plan_incomplete_three_urls_conversation_clarify():
    decision = WorkerRoute(
        worker="conversation",
        intent="conversation",
        dispatch=False,
        reply="Which paper first?",
    )
    ctx = {
        "custom_fields": {
            "paper1": "https://arxiv.org/pdf/2601.00001",
            "paper2": "https://arxiv.org/pdf/2601.00002",
        }
    }
    assert plan_incomplete(decision, ctx) is True


def test_plan_incomplete_with_dispatch_tasks_false():
    decision = WorkerRoute(
        worker="conversation",
        intent="conversation",
        dispatch=False,
        multi_action=True,
        dispatch_tasks=[
            DispatchTask(
                worker="gist",
                intent="source_summary",
                dispatch=True,
                source_field="paper1",
                source_reference="https://arxiv.org/pdf/2601.00001",
            ),
        ],
    )
    ctx = {
        "custom_fields": {
            "paper1": "https://arxiv.org/pdf/2601.00001",
            "paper2": "https://arxiv.org/pdf/2601.00002",
        }
    }
    assert plan_incomplete(decision, ctx) is False


def test_routing_binding_hints_lists_fields_and_jobs():
    hints = routing_binding_hints(
        {
            "custom_fields": {"paper1": "https://arxiv.org/pdf/2601.00001"},
            "session_state": {
                "active_jobs": [{"job_id": "job_x", "worker": "gist", "status": "running"}]
            },
        }
    )
    assert hints["url_field_rows"][0]["field"] == "paper1"
    assert hints["job_rows"][0]["job_id"] == "job_x"


def test_should_append_reply_only_with_tasks_and_executable():
    partial = WorkerRoute(
        worker="conversation",
        intent="conversation",
        dispatch=False,
        reply="Which field is the third paper?",
        dispatch_tasks=[
            DispatchTask(
                worker="gist",
                intent="source_summary",
                dispatch=True,
                source_field="paper1",
            ),
        ],
    )
    assert should_append_supervisor_reply(partial, had_executable_tasks=True) is True
    assert should_append_supervisor_reply(partial, had_executable_tasks=False) is False
    clarify_only = WorkerRoute(
        worker="conversation",
        intent="conversation",
        dispatch=False,
        reply="Which paper?",
    )
    assert should_append_supervisor_reply(clarify_only, had_executable_tasks=True) is False


def test_structural_gist_connect_target_priming_from_genesis_utterance():
    from app.agents.supervisor_plan_contract import (
        structural_gist_connect_target_priming,
        structural_gist_link_companion_expansion,
    )

    text = "Provide me with a high level summary of this paper and also get it connected to the Genesis node."
    decision = WorkerRoute(
        worker="gist",
        intent="source_summary",
        dispatch=True,
        source_field="paper",
        source_reference="https://arxiv.org/pdf/2610.38568",
    )
    ctx = {
        "graph_candidates": [
            {"id": "genesis_global", "title": "Genesis", "node_kind": "CONCEPT_M"},
        ],
    }
    primed = structural_gist_connect_target_priming(decision, ctx, text)
    assert primed.target_ids == ["genesis_global"]
    out = structural_gist_link_companion_expansion(primed, ctx)
    assert len(out.dispatch_tasks) == 2


def test_structural_running_gist_link_repair_overrides_retrieval():
    from app.agents.supervisor_plan_contract import structural_running_gist_link_repair

    text = "You are supposed to connect that node to the Genesis node."
    ctx = {
        "graph_candidates": [
            {"id": "genesis_global", "title": "Genesis", "node_kind": "CONCEPT_M"}
        ],
        "session_state": {
            "active_jobs": [
                {"job_id": "job_gist_run", "worker": "gist", "status": "running"},
            ],
        },
    }
    decision = WorkerRoute(worker="retrieval", intent="retrieval", dispatch=True)
    out = structural_running_gist_link_repair(decision, ctx, text)
    assert out.worker == "link"
    assert out.defer is True
    assert out.after_job_ids == ["job_gist_run"]
    assert out.target_ids == ["genesis_global"]


def test_structural_gist_link_companion_without_multi_action_flag():
    from app.agents.dispatch_materializer import materialize_dispatches
    from app.agents.supervisor_plan_contract import structural_gist_link_companion_expansion

    decision = WorkerRoute(
        worker="gist",
        intent="source_summary",
        dispatch=True,
        source_field="paper",
        source_reference="https://arxiv.org/pdf/2610.38568",
        target_ids=["genesis_global"],
    )
    ctx = {
        "graph_candidates": [
            {"id": "genesis_global", "title": "Genesis", "node_kind": "CONCEPT_M"},
        ],
    }
    out = structural_gist_link_companion_expansion(decision, ctx)
    assert len(out.dispatch_tasks) == 2
    assert out.dispatch_tasks[1].worker == "link"
    wired = materialize_dispatches(
        out,
        effective_text="summarize and link",
        custom_fields={"paper": decision.source_reference},
        session_jobs={},
        dispatch_allowed=True,
    )
    assert wired.decisions[1].defer is True
    assert "gist" in (wired.decisions[1].after_affinity_keys or [])


def test_structural_multi_action_expansion_builds_gist_and_link_tasks():
    from app.agents.supervisor_plan_contract import structural_multi_action_dispatch_expansion

    decision = WorkerRoute(
        worker="gist",
        intent="source_summary",
        dispatch=True,
        multi_action=True,
        source_field="paper",
        source_reference="https://arxiv.org/pdf/2610.38568",
        target_ids=["genesis_global"],
    )
    ctx = {
        "graph_candidates": [
            {"id": "genesis_global", "title": "Genesis", "node_kind": "CONCEPT_M"},
        ],
    }
    out = structural_multi_action_dispatch_expansion(decision, ctx)
    assert len(out.dispatch_tasks) == 2
    assert out.dispatch_tasks[0].worker == "gist"
    assert out.dispatch_tasks[1].worker == "link"
    assert out.dispatch_tasks[1].target_ids == ["genesis_global"]


def test_structural_multi_url_fallback_builds_three_tasks():
    from app.agents.supervisor_plan_contract import structural_multi_url_dispatch_fallback

    decision = WorkerRoute(
        worker="conversation",
        intent="conversation",
        dispatch=False,
        reply="I'll summarize them.",
    )
    ctx = {
        "custom_fields": {
            "paper1": "https://arxiv.org/pdf/2601.00001",
            "paper2": "https://arxiv.org/pdf/2601.00002",
            "paper3": "https://arxiv.org/pdf/2601.00003",
        }
    }
    out = structural_multi_url_dispatch_fallback(decision, ctx)
    assert len(out.dispatch_tasks) == 3
    assert out.dispatch_tasks[2].worker == "intradoc"


def test_supervisor_max_tokens_scales_with_url_fields():
    from app.agents.supervisor_plan_contract import supervisor_completion_floor

    assert supervisor_max_tokens({}) == supervisor_completion_floor()
    multi = supervisor_max_tokens(
        {
            "custom_fields": {
                "a": "https://a",
                "b": "https://b",
                "c": "https://c",
            }
        }
    )
    assert multi >= 1024
    assert multi <= 2048


def test_structural_pinned_root_single_target_link():
    route = structural_pinned_root_single_target_link(
        {"root_id": "root_1"},
        {
            "graph_candidates": [
                {"id": "genesis_x", "title": "Genesis", "node_kind": "CONCEPT_M"},
                {"id": "root_1", "title": "Paper", "node_kind": "ROOT"},
                {"id": "hub_1", "title": "Hub", "node_kind": "CONCEPT_M"},
            ]
        },
    )
    assert route is not None
    assert route.worker == "link"
    assert route.target_ids == ["hub_1"]


def test_routing_binding_hints_includes_crowded_hubs():
    hints = routing_binding_hints(
        {"reorg_hub_candidates": [{"id": "h1", "title": "Crowded", "degree": 9}]}
    )
    assert hints["crowded_hub_rows"][0]["id"] == "h1"
