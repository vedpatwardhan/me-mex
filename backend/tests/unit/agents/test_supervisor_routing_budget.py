from app.agents.routing.supervisor_routing_budget import (
    plan_incomplete,
    should_append_supervisor_reply,
    supervisor_completion_floor,
    supervisor_max_tokens,
)
from app.llm.schemas import DispatchTask, WorkerRoute


def test_plan_incomplete_three_urls_conversation_clarify():
    decision = WorkerRoute(
        worker="conversation",
        intent="conversation",
        dispatch=False,
        reply="Which paper should I summarize?",
    )
    ctx = {
        "custom_fields": {
            "paper1": "https://arxiv.org/pdf/1",
            "paper2": "https://arxiv.org/pdf/2",
            "paper3": "https://arxiv.org/pdf/3",
        },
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
                source_reference="https://arxiv.org/pdf/1",
            ),
            DispatchTask(
                worker="intradoc",
                intent="source_analysis",
                dispatch=True,
                source_field="paper3",
                source_reference="https://arxiv.org/pdf/3",
            ),
        ],
    )
    ctx = {
        "custom_fields": {
            "paper1": "https://arxiv.org/pdf/1",
            "paper2": "https://arxiv.org/pdf/2",
            "paper3": "https://arxiv.org/pdf/3",
        },
    }
    assert plan_incomplete(decision, ctx) is False


def test_should_append_reply_only_with_tasks_and_executable():
    partial = WorkerRoute(
        worker="conversation",
        intent="conversation",
        dispatch=False,
        reply="Starting gist for paper1.",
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


def test_should_append_reply_false_for_clarify_only():
    clarify_only = WorkerRoute(
        worker="conversation",
        intent="conversation",
        dispatch=False,
        reply="Which paper?",
        dispatch_tasks=[],
    )
    assert should_append_supervisor_reply(clarify_only, had_executable_tasks=True) is False


def test_supervisor_max_tokens_scales_with_open_jobs():
    ctx = {
        "custom_fields": {"paper": "https://arxiv.org/pdf/1"},
        "session_state": {
            "active_jobs": [{"job_id": "a"}, {"job_id": "b"}],
            "pending_jobs": [{"job_id": "p"}],
        },
    }
    assert supervisor_max_tokens(ctx) >= supervisor_completion_floor()
