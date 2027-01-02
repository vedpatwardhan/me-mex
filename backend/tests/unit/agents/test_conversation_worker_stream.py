from unittest.mock import patch

import pytest
from app.agents.turn.conversation_utterance import UtteranceIntent
from app.agents.workers import conversation as conversation_worker_mod
from app.db import ToolContext


@pytest.mark.asyncio
async def test_clarify_turn_uses_clarification_intent(store, project):
    ctx = ToolContext(project_id=project.id, thread_id="t1", store=store)
    seen: dict = {}

    async def mock_astream_intent_utterance(**kwargs):
        seen.update(kwargs)
        kwargs["tokens"].append("ok")
        yield {"type": "token", "content": "ok", "source": "conversation"}

    turn_state = {
        "clarify": {"error_code": "chain_plan_incomplete", "detail": {}},
        "supervisor_decision": {},
    }
    worker_context = {"turn_state": turn_state, "session_briefing": {}}

    with patch.object(
        conversation_worker_mod,
        "_astream_intent_utterance",
        mock_astream_intent_utterance,
    ):
        events = []
        async for ev in conversation_worker_mod.astream_conversation_worker(
            ctx,
            "link after gist",
            context=worker_context,
        ):
            events.append(ev)

    assert events
    assert seen["intent"] == UtteranceIntent.CLARIFICATION
    assert seen["utterance_facts"]["error_code"] == "chain_plan_incomplete"
