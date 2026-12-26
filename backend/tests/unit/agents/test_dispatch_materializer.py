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


def _plan(*tasks: RouteTask, reply: str | None = None) -> SupervisorPlan:
    return SupervisorPlan(reply=reply, tasks=list(tasks))


def test_single_reference_unchanged():
    text = "gist https://arxiv.org/pdf/2601.00001"
    r = materialize_dispatches(
        _plan(RouteTask.model_validate(_gist_route().model_dump())),
        effective_text=text,
        custom_fields={},
        session_jobs={},
        dispatch_allowed=True,
    )
    assert len(r.decisions) == 1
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
        effective_text="gist all attached papers",
        custom_fields=fields,
        session_jobs={},
        dispatch_allowed=True,
    )
    assert r.clarification is None
    assert len(r.decisions) == 3
    assert {d.source_field for d in r.decisions} == {"paper1", "paper2", "paper3"}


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
        effective_text="link then reorg",
        custom_fields={},
        session_jobs={},
        dispatch_allowed=True,
    )
    assert r.clarification is None
    assert len(r.decisions) == 2
    assert r.decisions[1].defer is True
    assert r.decisions[1].after_affinity_keys == ["link"]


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
        effective_text="gist https://arxiv.org/pdf/2601.00001 then link",
        custom_fields={"paper": "https://arxiv.org/pdf/2601.00001"},
        session_jobs={},
        dispatch_allowed=True,
    )
    assert r.clarification is None
    assert len(r.decisions) == 2
    assert r.decisions[1].defer is True
    assert r.decisions[1].after_affinity_keys == ["gist"]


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
        effective_text="gist and link",
        custom_fields={"paper": "https://arxiv.org/pdf/2601.00001"},
        session_jobs={},
        dispatch_allowed=True,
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
        effective_text="hello",
        custom_fields={},
        session_jobs={},
        dispatch_allowed=True,
    )
    assert r.decisions == []
    assert r.clarification is not None
    assert r.clarification.code == "supervisor_invoke_failed"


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
        effective_text="mixed summaries",
        custom_fields=fields,
        session_jobs={},
        dispatch_allowed=True,
    )
    assert r.clarification is None
    assert len(r.decisions) == 3
    workers = {d.worker for d in r.decisions}
    assert workers == {"gist", "intradoc"}


def test_conversation_clarify_with_multiple_urls_materializer_gate():
    fields = {
        "paper1": "https://arxiv.org/pdf/2601.00001",
        "paper2": "https://arxiv.org/pdf/2601.00002",
    }
    decision = SupervisorPlan(reply="Which paper first?", tasks=[])
    r = materialize_dispatches(
        decision,
        effective_text="summarize both",
        custom_fields=fields,
        session_jobs={},
        dispatch_allowed=True,
    )
    assert r.decisions == []
    assert r.clarification is not None
    assert r.clarification.code == "multi_source_plan_required"


def test_multi_action_gate_single_pinned_field_clarifies():
    fields = {
        "paper1": "https://arxiv.org/pdf/2601.00001",
        "paper2": "https://arxiv.org/pdf/2601.00002",
    }
    pinned = _plan(
        RouteTask(
            worker="gist",
            intent="create_gist",
            dispatch=True,
            source_field="paper1",
            source_reference="https://arxiv.org/pdf/2601.00001",
        ),
    )
    r = materialize_dispatches(
        pinned,
        effective_text="gist both",
        custom_fields=fields,
        session_jobs={},
        dispatch_allowed=True,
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
        effective_text="pause that job",
        custom_fields={},
        session_jobs={"active_jobs": [{"job_id": "job_abc", "worker": "gist"}]},
        dispatch_allowed=True,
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
        effective_text="resume one delete another",
        custom_fields={},
        session_jobs=session,
        dispatch_allowed=True,
    )
    assert r.clarification is None
    assert len(r.decisions) == 2
    assert {d.intent for d in r.decisions} == {"resume_job", "delete_job"}
