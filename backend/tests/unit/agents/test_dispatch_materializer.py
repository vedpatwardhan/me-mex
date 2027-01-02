from app.agents.routing.dispatch_materializer import (
    ClarificationDetail,
    build_turn_clarify,
    materialize_dispatches,
)
from app.llm.schemas import RouteTask, SupervisorPlan, WorkerRoute


def _gist_route() -> WorkerRoute:
    return WorkerRoute(
        worker="gist",
        intent="create_gist",
        dispatch=True,
        reply=None,
    )


def _conversation_brief(reply: str = "Acknowledged.") -> RouteTask:
    return RouteTask(
        worker="conversation",
        intent="conversation",
        dispatch=False,
        reply=reply,
    )


def _specialist_routes(result) -> list:
    return [d for d in result.decisions if d.worker != "conversation"]


def _plan(*tasks: RouteTask, reply: str | None = None) -> SupervisorPlan:
    rows = list(tasks)
    if rows and not any(t.worker == "conversation" for t in rows):
        rows.append(_conversation_brief())
    return SupervisorPlan(reply=reply, tasks=rows)


def test_single_reference_unchanged():
    text = "gist https://arxiv.org/pdf/2601.00001"
    r = materialize_dispatches(
        _plan(RouteTask.model_validate(_gist_route().model_dump())),
        utterance=text,
        custom_fields={},
        session_jobs={},
    )
    assert len(_specialist_routes(r)) == 1
    assert r.clarification is None


def test_fan_out_same_worker_homogeneous():
    fields = {
        "paper1": "https://arxiv.org/pdf/2601.00001",
        "paper2": "https://arxiv.org/pdf/2601.00002",
        "paper3": "https://arxiv.org/pdf/2601.00003",
    }
    decision = _plan(
        RouteTask(
            worker="gist",
            intent="create_gist",
            dispatch=True,
            source_field="paper1",
            source_reference="https://arxiv.org/pdf/2601.00001",
        ),
        RouteTask(
            worker="gist",
            intent="create_gist",
            dispatch=True,
            source_field="paper2",
            source_reference="https://arxiv.org/pdf/2601.00002",
        ),
        RouteTask(
            worker="gist",
            intent="create_gist",
            dispatch=True,
            source_field="paper3",
            source_reference="https://arxiv.org/pdf/2601.00003",
        ),
    )
    r = materialize_dispatches(
        decision,
        utterance="gist all attached papers",
        custom_fields=fields,
        session_jobs={},
    )
    assert r.clarification is None
    assert len(_specialist_routes(r)) == 3
    assert {d.source_field for d in _specialist_routes(r)} == {"paper1", "paper2", "paper3"}


def test_tasks_link_then_reorg_chains():
    decision = _plan(
        RouteTask(
            worker="link",
            intent="create_link",
            dispatch=True,
            root_id="root_x",
            target_ids=["hub_y"],
        ),
        RouteTask(
            worker="reorg",
            intent="propose_reorg",
            dispatch=True,
            target_id="hub_y",
            defer=True,
            after_affinity_keys=["link"],
        ),
    )
    r = materialize_dispatches(
        decision,
        utterance="link then reorg",
        custom_fields={},
        session_jobs={},
    )
    assert r.clarification is None
    assert len(_specialist_routes(r)) == 2
    specialists = _specialist_routes(r)
    assert specialists[1].defer is True
    assert specialists[1].after_affinity_keys == ["link"]


def test_create_link_fills_target_ids_from_planning_contract():
    decision = _plan(
        RouteTask(
            worker="gist",
            intent="create_gist",
            dispatch=True,
            source_reference="https://arxiv.org/pdf/2601.00001",
        ),
        RouteTask(
            worker="link",
            intent="create_link",
            dispatch=True,
            defer=True,
            after_affinity_keys=["gist"],
        ),
        RouteTask(
            worker="conversation",
            intent="conversation",
            dispatch=False,
            reply="Summary and Genesis link queued.",
        ),
    )
    r = materialize_dispatches(
        decision,
        utterance="summarize and connect to Genesis",
        custom_fields={"paper": "https://arxiv.org/pdf/2601.00001"},
        session_jobs={},
        routing_context={
            "planning_contract": {"link_target_ids": ["genesis_proj_test"]},
        },
    )
    assert r.clarification is None
    link = next(d for d in r.decisions if d.worker == "link")
    assert link.target_ids == ["genesis_proj_test"]


def test_tasks_sequential_chain_requires_explicit_blockers():
    decision = _plan(
        RouteTask(
            worker="gist",
            intent="create_gist",
            dispatch=True,
            source_reference="https://arxiv.org/pdf/2601.00001",
        ),
        RouteTask(
            worker="link",
            intent="create_link",
            dispatch=True,
            root_id="root_x",
            target_ids=["hub_y"],
            defer=True,
            after_affinity_keys=["gist"],
        ),
    )
    r = materialize_dispatches(
        decision,
        utterance="gist https://arxiv.org/pdf/2601.00001 then link",
        custom_fields={"paper": "https://arxiv.org/pdf/2601.00001"},
        session_jobs={},
    )
    assert r.clarification is None
    assert len(_specialist_routes(r)) == 2
    specialists = _specialist_routes(r)
    assert specialists[1].defer is True
    assert specialists[1].after_affinity_keys == ["gist"]


def test_tasks_chain_plan_incomplete_without_blockers():
    decision = _plan(
        RouteTask(
            worker="gist",
            intent="create_gist",
            dispatch=True,
            source_reference="https://arxiv.org/pdf/2601.00001",
        ),
        RouteTask(
            worker="link",
            intent="create_link",
            dispatch=True,
            target_ids=["hub_y"],
        ),
    )
    r = materialize_dispatches(
        decision,
        utterance="gist and link",
        custom_fields={"paper": "https://arxiv.org/pdf/2601.00001"},
        session_jobs={},
    )
    assert r.decisions == []
    assert r.clarification is not None
    assert r.clarification.code == "chain_plan_incomplete"


def test_supervisor_invoke_failed_source_error_clarifies():
    decision = SupervisorPlan(
        reply=None,
        tasks=[],
        source_error="supervisor_invoke_failed",
    )
    r = materialize_dispatches(
        decision,
        utterance="hello",
        custom_fields={},
        session_jobs={},
    )
    assert r.decisions == []
    assert r.clarification is not None
    assert r.clarification.code == "supervisor_invoke_failed"


def test_create_gist_title_body_without_url_materializes():
    decision = _plan(
        RouteTask(
            worker="gist",
            intent="create_gist",
            dispatch=True,
            title="ERA",
            content="Embodied rollout",
        ),
    )
    r = materialize_dispatches(
        decision,
        utterance="Commit a ROOT titled ERA",
        custom_fields={"title": "ERA", "gist": "Embodied rollout"},
        session_jobs={},
    )
    assert r.clarification is None
    specialists = _specialist_routes(r)
    assert len(specialists) == 1
    assert specialists[0].title == "ERA"
    assert specialists[0].content == "Embodied rollout"
    assert specialists[0].gist_ingest_mode == "title_body"


def test_missing_conversation_task_clarifies():
    decision = _plan(
        RouteTask(
            worker="gist",
            intent="create_gist",
            dispatch=True,
            source_field="paper",
            source_reference="https://arxiv.org/pdf/2601.00001",
        ),
    )
    decision.tasks = [t for t in decision.tasks if t.worker != "conversation"]
    r = materialize_dispatches(
        decision,
        utterance="gist",
        custom_fields={"paper": "https://arxiv.org/pdf/2601.00001"},
        session_jobs={},
    )
    assert r.clarification is not None
    assert r.clarification.code == "conversation_task_required"


def test_build_turn_clarify_uses_code_as_route_and_renames_supervisor_message():
    payload = build_turn_clarify(
        ClarificationDetail(
            code="supervisor_source_error",
            detail={"message": "bad url"},
        )
    )
    assert payload["error_code"] == "supervisor_source_error"
    assert payload["route"] == "supervisor_source_error"
    assert payload["detail"]["supervisor_message"] == "bad url"
    assert "message" not in payload["detail"]


def test_tasks_mixed_workers():
    fields = {
        "paper1": "https://arxiv.org/pdf/2601.00001",
        "paper2": "https://arxiv.org/pdf/2601.00002",
        "paper3": "https://arxiv.org/pdf/2601.00003",
    }
    decision = _plan(
        RouteTask(
            worker="gist",
            intent="create_gist",
            dispatch=True,
            source_field="paper1",
            source_reference="https://arxiv.org/pdf/2601.00001",
        ),
        RouteTask(
            worker="gist",
            intent="create_gist",
            dispatch=True,
            source_field="paper2",
            source_reference="https://arxiv.org/pdf/2601.00002",
        ),
        RouteTask(
            worker="intradoc",
            intent="create_intradoc",
            dispatch=True,
            source_field="paper3",
            source_reference="https://arxiv.org/pdf/2601.00003",
        ),
    )
    r = materialize_dispatches(
        decision,
        utterance="mixed summaries",
        custom_fields=fields,
        session_jobs={},
    )
    assert r.clarification is None
    assert len(_specialist_routes(r)) == 3
    workers = {d.worker for d in _specialist_routes(r)}
    assert workers == {"gist", "intradoc"}


def test_conversation_clarify_with_multiple_urls_materializer_gate():
    fields = {
        "paper1": "https://arxiv.org/pdf/2601.00001",
        "paper2": "https://arxiv.org/pdf/2601.00002",
    }
    decision = SupervisorPlan(reply="Which paper first?", tasks=[])
    r = materialize_dispatches(
        decision,
        utterance="summarize both",
        custom_fields=fields,
        session_jobs={},
    )
    assert r.decisions == []
    assert r.clarification is not None
    assert r.clarification.code == "multi_source_plan_required"


def test_multi_action_gate_single_pinned_field_clarifies():
    fields = {
        "paper1": "https://arxiv.org/pdf/2601.00001",
        "paper2": "https://arxiv.org/pdf/2601.00002",
    }
    pinned = SupervisorPlan(
        reply=None,
        tasks=[
            RouteTask(
                worker="gist",
                intent="create_gist",
                dispatch=True,
                source_field="paper1",
                source_reference="https://arxiv.org/pdf/2601.00001",
            ),
        ],
    )
    r = materialize_dispatches(
        pinned,
        utterance="gist both",
        custom_fields=fields,
        session_jobs={},
    )
    assert r.decisions == []
    assert r.clarification is not None
    assert r.clarification.code == "multi_source_plan_required"


def test_job_control_requires_known_job_id():
    decision = _plan(
        RouteTask(
            worker="job_control",
            intent="pause_job",
            dispatch=True,
            target_id="job_unknown",
        ),
    )
    r = materialize_dispatches(
        decision,
        utterance="pause that job",
        custom_fields={},
        session_jobs={"active_jobs": [{"job_id": "job_abc", "worker": "gist"}]},
    )
    assert r.decisions == []
    assert r.clarification is not None
    assert r.clarification.code == "job_id_unknown"


def test_job_control_tasks_materialize():
    decision = _plan(
        RouteTask(
            worker="job_control",
            intent="resume_job",
            dispatch=True,
            target_id="job_abc",
        ),
        RouteTask(
            worker="job_control",
            intent="delete_job",
            dispatch=True,
            target_id="job_def",
        ),
    )
    session = {
        "active_jobs": [
            {"job_id": "job_abc", "worker": "gist"},
            {"job_id": "job_def", "worker": "intradoc"},
        ]
    }
    r = materialize_dispatches(
        decision,
        utterance="resume one delete another",
        custom_fields={},
        session_jobs=session,
    )
    assert r.clarification is None
    assert len(_specialist_routes(r)) == 2
    assert {d.intent for d in _specialist_routes(r)} == {"resume_job", "delete_job"}


def test_create_gist_url_sets_ingest_mode():
    decision = _plan(
        RouteTask(
            worker="gist",
            intent="create_gist",
            dispatch=True,
            source_field="paper",
            source_reference="https://arxiv.org/pdf/2601.00001",
        ),
    )
    r = materialize_dispatches(
        decision,
        utterance="summarize paper",
        custom_fields={"paper": "https://arxiv.org/pdf/2601.00001"},
        session_jobs={},
    )
    assert r.clarification is None
    gist_row = next(d for d in _specialist_routes(r) if d.worker == "gist")
    assert gist_row.gist_ingest_mode == "url"


def test_create_link_without_root_clarifies():
    decision = _plan(
        RouteTask(
            worker="link",
            intent="create_link",
            dispatch=True,
            target_ids=["hub_y"],
        ),
    )
    r = materialize_dispatches(
        decision,
        utterance="connect",
        custom_fields={},
        session_jobs={},
    )
    assert r.decisions == []
    assert r.clarification is not None
    assert r.clarification.code == "link_root_required"


def test_propose_link_requires_chain_metadata():
    decision = _plan(
        RouteTask(
            worker="link",
            intent="propose_link",
            dispatch=True,
        ),
    )
    r = materialize_dispatches(
        decision,
        utterance="gist paper",
        custom_fields={},
        session_jobs={},
    )
    assert r.decisions == []
    assert r.clarification is not None
    assert r.clarification.code == "link_resolution"


def test_propose_link_chained_after_gist_materializes():
    decision = _plan(
        RouteTask(
            worker="gist",
            intent="create_gist",
            dispatch=True,
            source_reference="https://arxiv.org/pdf/2601.00001",
        ),
        RouteTask(
            worker="link",
            intent="propose_link",
            dispatch=True,
            defer=True,
            after_affinity_keys=["gist"],
        ),
    )
    r = materialize_dispatches(
        decision,
        utterance="summarize",
        custom_fields={"paper": "https://arxiv.org/pdf/2601.00001"},
        session_jobs={},
    )
    assert r.clarification is None
    propose = next(d for d in _specialist_routes(r) if d.intent == "propose_link")
    assert propose.defer is True
    assert not propose.target_ids


def test_delete_link_resolves_edge_from_root_and_target(store, project):
    from app.db import ToolContext
    from app.tools import gist
    from app.tools import link as link_tools

    ctx = ToolContext(project_id=project.id, thread_id="mat-link-edge", store=store)
    root = gist.create_or_update_root_gist(ctx, title="R", gist="g")
    hub = gist.create_or_update_root_gist(ctx, title="Hub", gist="h")
    created = link_tools.create_root_insight_edges(
        ctx, root_id=root["root_id"], target_ids=[hub["root_id"]]
    )
    edge_id = created["edge_ids"][0]
    decision = _plan(
        RouteTask(
            worker="link",
            intent="delete_link",
            dispatch=True,
            root_id=root["root_id"],
            target_id=hub["root_id"],
        ),
    )
    r = materialize_dispatches(
        decision,
        utterance="remove link",
        custom_fields={},
        session_jobs={},
        routing_context={"selected_node_ids": [root["root_id"]]},
        store=store,
        project_id=project.id,
    )
    assert r.clarification is None
    row = next(d for d in _specialist_routes(r) if d.worker == "link")
    assert row.target_id == edge_id


def test_intradoc_raw_text_ignores_bad_source_field():
    decision = _plan(
        RouteTask(
            worker="intradoc",
            intent="create_intradoc",
            dispatch=True,
            source_field="paper",
            source_reference="not-a-valid-url",
            root_id="root_abc",
        ),
    )
    r = materialize_dispatches(
        decision,
        utterance="deep read pasted excerpt",
        custom_fields={
            "raw_text": "Methods and results about sim-to-real transfer.",
        },
        session_jobs={},
        routing_context={"selected_node_ids": ["root_abc"]},
        store=None,
        project_id="proj",
    )
    assert r.clarification is None
    row = next(d for d in _specialist_routes(r) if d.worker == "intradoc")
    assert row.intradoc_ingest_mode in ("raw_text", "anchor_root")


def test_create_intradoc_url_sets_ingest_mode():
    decision = _plan(
        RouteTask(
            worker="intradoc",
            intent="create_intradoc",
            dispatch=True,
            source_field="paper",
            source_reference="https://arxiv.org/pdf/2601.00001",
        ),
    )
    r = materialize_dispatches(
        decision,
        utterance="deep read",
        custom_fields={"paper": "https://arxiv.org/pdf/2601.00001"},
        session_jobs={},
    )
    assert r.clarification is None
    row = next(d for d in _specialist_routes(r) if d.worker == "intradoc")
    assert row.intradoc_ingest_mode == "url"


def test_create_intradoc_anchor_root_sets_mode():
    decision = _plan(
        RouteTask(
            worker="intradoc",
            intent="create_intradoc",
            dispatch=True,
            root_id="root_anchor",
        ),
    )
    r = materialize_dispatches(
        decision,
        utterance="attach excerpt",
        custom_fields={"raw_text": "Pasted excerpt about the method."},
        session_jobs={},
    )
    assert r.clarification is None
    row = next(d for d in _specialist_routes(r) if d.worker == "intradoc")
    assert row.intradoc_ingest_mode == "anchor_root"


def test_update_intradoc_without_target_clarifies():
    decision = _plan(
        RouteTask(
            worker="intradoc",
            intent="update_intradoc",
            dispatch=True,
            content="Tighter description.",
        ),
    )
    r = materialize_dispatches(
        decision,
        utterance="revise concept",
        custom_fields={},
        session_jobs={},
    )
    assert r.decisions == []
    assert r.clarification is not None
    assert r.clarification.code == "intradoc_target_required"


def test_update_gist_without_root_clarifies():
    decision = _plan(
        RouteTask(
            worker="gist",
            intent="update_gist",
            dispatch=True,
            content="Make it shorter.",
        ),
    )
    r = materialize_dispatches(
        decision,
        utterance="revise gist",
        custom_fields={},
        session_jobs={},
    )
    assert r.decisions == []
    assert r.clarification is not None
    assert r.clarification.code == "gist_root_required"


def test_propose_reorg_without_hub_clarifies():
    decision = _plan(
        RouteTask(
            worker="reorg",
            intent="propose_reorg",
            dispatch=True,
        ),
    )
    r = materialize_dispatches(
        decision,
        utterance="split crowded hubs",
        custom_fields={},
        session_jobs={},
    )
    assert r.decisions == []
    assert r.clarification is not None
    assert r.clarification.code == "reorg_hub_required"


def test_update_mutable_without_target_clarifies():
    decision = _plan(
        RouteTask(
            worker="reorg",
            intent="update_mutable",
            dispatch=True,
            content="New body.",
        ),
    )
    r = materialize_dispatches(
        decision,
        utterance="edit note",
        custom_fields={},
        session_jobs={},
    )
    assert r.decisions == []
    assert r.clarification is not None
    assert r.clarification.code == "mutable_target_required"


def test_save_scope_force_rewrite_on_custom_fields():
    decision = _plan(
        RouteTask(
            worker="project_scope",
            intent="save_scope",
            dispatch=True,
        ),
    )
    r = materialize_dispatches(
        decision,
        utterance="redo scope entirely",
        custom_fields={"force_project_scope": "1"},
        session_jobs={},
        routing_context={"planning_contract": {"force_project_scope": True}},
    )
    assert r.clarification is None
    row = next(d for d in _specialist_routes(r) if d.worker == "project_scope")
    assert row.scope_force_rewrite is True


def test_update_scope_force_rewrite_on_custom_fields():
    decision = _plan(
        RouteTask(
            worker="project_scope",
            intent="update_scope",
            dispatch=True,
        ),
    )
    r = materialize_dispatches(
        decision,
        utterance="replace scope entirely",
        custom_fields={"force_scope_rewrite": "1"},
        session_jobs={},
        routing_context={"project_scope_status": "committed"},
    )
    assert r.clarification is None
    row = next(d for d in _specialist_routes(r) if d.worker == "project_scope")
    assert row.scope_force_rewrite is True


def test_update_scope_clarifies_when_intro_unset():
    decision = _plan(
        RouteTask(
            worker="project_scope",
            intent="update_scope",
            dispatch=True,
        ),
    )
    r = materialize_dispatches(
        decision,
        utterance="save scope: robotics",
        custom_fields={},
        session_jobs={},
        routing_context={"project_scope_status": "unset"},
    )
    assert r.decisions == []
    assert r.clarification is not None
    assert r.clarification.code == "scope_update_requires_committed"
