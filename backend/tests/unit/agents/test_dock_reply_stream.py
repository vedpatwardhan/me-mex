from unittest.mock import patch

import pytest
from app.agents.turn import dock_reply_stream
from app.agents.turn.conversation_utterance import UtteranceIntent


@pytest.mark.asyncio
async def test_clarify_turn_uses_clarification_intent():
    tokens: list[str] = []
    seen: dict = {}

    async def mock_astream_intent_utterance(**kwargs):
        seen.update(kwargs)
        kwargs["tokens"].append("ok")
        yield {"type": "token", "content": "ok", "source": "conversation"}

    with patch.object(
        dock_reply_stream,
        "astream_intent_utterance",
        mock_astream_intent_utterance,
    ):
        events = []
        async for ev in dock_reply_stream.astream_conversation_reply(
            turn_state={
                "clarify": {"error_code": "chain_plan_incomplete", "detail": {}},
                "supervisor_decision": {},
            },
            text="link after gist",
            briefing={},
            project_scope="",
            user_fields={},
            thread_id="t1",
            tokens=tokens,
        ):
            events.append(ev)

    assert events
    assert tokens == ["ok"]
    assert seen["intent"] == UtteranceIntent.CLARIFICATION
    assert seen["utterance_facts"]["error_code"] == "chain_plan_incomplete"
