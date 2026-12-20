from app.agents.turn.conversation_utterance import (
    UtteranceIntent,
    _job_status_fallback,
    _status_reply_violates,
    build_conversation_turn,
)


def test_status_reply_violates_control_verbs():
    assert _status_reply_violates("It is running; you can pause it if needed.")
    assert not _status_reply_violates("The gist job is still running.")


def test_job_status_fallback_omits_control_verbs():
    text = _job_status_fallback(
        {"label": "Third paper gist", "worker": "gist", "job_status": "running"}
    )
    assert "running" in text.lower()
    assert "pause" not in text.lower()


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
