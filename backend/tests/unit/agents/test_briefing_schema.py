import pytest
from app.agents.session.briefing import SessionBriefing


@pytest.mark.dock_turn_plane
def test_session_briefing_keys():
    b: SessionBriefing = {
        "project_scope_snippet": "x",
        "dock_phase": "research",
        "active_jobs": [{"job_id": "j1", "kind": "retrieval", "status": "running"}],
        "last_route": "retrieval",
        "pending_approval_count": 0,
    }
    assert b["active_jobs"][0]["job_id"] == "j1"
