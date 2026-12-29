import pytest
from app.agents.session.briefing import CONVERSATION_BRIEFING_KEYS, conversation_briefing_payload
from app.agents.turn.conversation_utterance import (
    UtteranceIntent,
    astream_dock_conversation_reply,
    build_conversation_llm_input,
    conversation_prompt_inputs,
)
from app.config import settings
from app.prompts import load_prompt


@pytest.mark.asyncio
@pytest.mark.llm
@pytest.mark.xdist_group(name="llm")
async def test_astream_live_yields_tokens_before_full_reply():
    if settings.CHAT_LLM_MODE != "live":
        pytest.skip("CHAT_LLM_MODE is not live (set in backend/.env.test)")
    inp = {
        "text": "Say hello in one short sentence.",
        "project_scope": "Research project.",
    }
    parts: list[str] = []
    async for piece in astream_dock_conversation_reply(inp):
        parts.append(piece)
    reply = "".join(parts).strip()
    assert parts
    assert reply
    assert len(reply.split()) <= 25


def test_conversation_briefing_payload_omits_empty_and_extras():
    briefing = {
        "project_scope_snippet": "Robotics",
        "scope_complete": True,
        "dock_phase": "research",
        "active_jobs": [],
        "recommendation_cards": [{"title": "hidden"}],
        "proactive_script": "skip",
    }
    payload = conversation_briefing_payload(briefing)
    assert payload["project_scope_snippet"] == "Robotics"
    assert "recommendation_cards" not in payload
    assert "proactive_script" not in payload
    assert "active_jobs" not in payload
    assert set(payload.keys()).issubset(set(CONVERSATION_BRIEFING_KEYS))


def test_clarification_intent_includes_custom_fields():
    inputs = build_conversation_llm_input(
        intent=UtteranceIntent.CLARIFICATION,
        user_message="what is my name?",
        briefing={"scope_complete": False, "active_jobs": []},
        project_scope="",
        user_fields={"name": "Ved", "paper": "https://arxiv.org/pdf/2605.11550"},
        utterance_facts={"error_code": "scope_gate", "detail": {}},
    )
    assert '"name": "Ved"' in inputs["text"]
    assert "2605.11550" in inputs["text"]


def test_supervisor_brief_includes_custom_fields():
    inputs = build_conversation_llm_input(
        intent=UtteranceIntent.SUPERVISOR_BRIEF,
        user_message="Summarize this paper.",
        briefing={"active_jobs": [], "scope_complete": True},
        project_scope="Research project scope",
        user_fields={"paper": "https://arxiv.org/pdf/2605.11550", "name": "Ved"},
        utterance_facts={"supervisor_brief": "Starting gist.", "planned_workers": ["gist"]},
    )
    assert "2605.11550" in inputs["text"]
    assert "supervisor_brief" in inputs["text"]
    assert '"name": "Ved"' in inputs["text"]
    assert "gist" in inputs["text"]


def test_conversation_prompt_uses_completed_results_as_only_source_evidence():
    inputs = conversation_prompt_inputs(
        text="What does the paper say about its method?",
        briefing={
            "pending_approval_count": 1,
            "active_jobs": [{"worker": "gist", "status": "running", "label": "paper"}],
            "completed_worker_results": [
                {
                    "worker": "gist",
                    "source_title": "Paper A",
                    "result": "It evaluates a latent world-action model.",
                }
            ],
            "recommendation_cards": [{"title": "not conversational evidence"}],
        },
        project_scope="Research project scope",
        user_fields={
            "name": "Ved",
            "paper": "https://arxiv.org/pdf/2605.11550",
        },
    )
    assert '"pending_approval_count": 1' in inputs["text"]
    assert "It evaluates a latent world-action model." in inputs["text"]
    assert "not conversational evidence" not in inputs["text"]
    assert '"name": "Ved"' in inputs["text"]
    assert "2605.11550" in inputs["text"]
    prompt = load_prompt("conversation", project_scope="Research project scope")
    assert "Only `completed_worker_results`" in prompt
    assert "Never infer a title, method, finding, or conclusion" in prompt
    assert "When `session_briefing.scope_complete` is false" in prompt
    assert "define the project scope" in prompt
    assert "supervisor_brief" in prompt
    assert "worker_completion" in prompt
