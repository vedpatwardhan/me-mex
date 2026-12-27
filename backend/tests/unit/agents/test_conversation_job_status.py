from app.agents.turn.conversation_utterance import (
    UtteranceIntent,
    build_conversation_llm_input,
)


def test_job_status_intent_in_build_conversation_llm_input():
    inp = build_conversation_llm_input(
        intent=UtteranceIntent.JOB_STATUS,
        user_message="Is my gist done?",
        briefing={"active_jobs": [{"worker": "gist", "status": "running"}]},
        project_scope="Research.",
        utterance_facts={"label": "gist", "job_status": "running"},
    )
    assert UtteranceIntent.JOB_STATUS.value in inp["text"]
    assert "running" in inp["text"]
