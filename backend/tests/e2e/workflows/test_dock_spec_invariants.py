import pytest
from app.agents.session.session_plane import build_session_briefing
from app.agents.turn.conversation_turn import astream_conversation_turn


@pytest.mark.dock_turn_plane
def test_spec_surface_exists():
    assert callable(build_session_briefing)
    assert callable(astream_conversation_turn)
