from app.agents.conversation_utterance import (
    UtteranceIntent,
    _job_status_fallback,
    _status_reply_violates,
    build_conversation_turn,
)
from app.agents.supervisor_plan_contract import repair_status_only_route
from app.llm.schemas import WorkerRoute


def test_status_reply_violates_control_verbs():
    assert _status_reply_violates("It is running; you can pause it if needed.")
    assert not _status_reply_violates("The gist job is still running.")


def test_job_status_fallback_omits_control_verbs():
    text = _job_status_fallback(
        {"label": "Third paper gist", "worker": "gist", "job_status": "running"}
    )
    assert "running" in text.lower()
    assert "pause" not in text.lower()


def test_repair_status_only_route_downgrades_job_control():
    decision = WorkerRoute(
        worker="job_control",
        intent="job_control",
        dispatch=True,
        job_action="pause",
        target_id="job-1",
    )
    fixed = repair_status_only_route(
        decision,
        "What is the status of the third paper gist? Just a status check.",
    )
    assert fixed.intent == "status"
    assert fixed.worker == "conversation"
    assert fixed.job_action is None


def test_job_status_intent_in_build_conversation_turn():
    inp = build_conversation_turn(
        intent=UtteranceIntent.JOB_STATUS,
        user_message="status?",
        briefing={"active_jobs": [{"job_id": "j1", "status": "running", "worker": "gist"}]},
        project_scope="Robotics",
        utterance_facts={"job_status": "running", "label": "gist", "worker": "gist"},
    )
    assert "job_status" in inp["text"]
    assert UtteranceIntent.JOB_STATUS.value in inp["text"]
