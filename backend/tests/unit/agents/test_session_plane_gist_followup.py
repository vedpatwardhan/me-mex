from app.agents.session import session_plane
from app.services.checkpoints import JsonCheckpointStore


def test_terminal_gist_schedules_completion_turn(project, tmpdir_checkpoint, monkeypatch):
    monkeypatch.setattr(
        session_plane,
        "_checkpoint",
        JsonCheckpointStore(str(tmpdir_checkpoint)),
    )
    scheduled: list[dict] = []
    monkeypatch.setattr(
        "app.agents.turn.completion_turn.schedule_completion_turn",
        lambda **kwargs: scheduled.append(kwargs),
    )
    events = []
    monkeypatch.setattr(
        session_plane,
        "publish_session_event",
        lambda _thread_id, event: events.append(event),
    )

    session_plane.observer_ingest_job(
        project_id=project.id,
        thread_id="gist-followup-test",
        job={
            "job_id": "job-gist-followup",
            "worker": "gist",
            "kind": "gist",
            "label": "Give me a short summary of this paper",
            "request_text": "Give me a short summary of this paper",
            "status": "awaiting_approval",
            "approval_id": "approval-gist-followup",
            "project_id": project.id,
            "thread_id": "gist-followup-test",
        },
        worker_output={
            "reply": "A source summary.",
            "source_summary": "A source-grounded summary of the linked paper.",
            "source_title": "Paper from May 2026",
            "source_url": "https://arxiv.org/pdf/2605.11550",
            "approval_id": "approval-gist-followup",
            "graph_write": False,
        },
    )

    assert len(scheduled) == 1
    assert scheduled[0]["job"]["job_id"] == "job-gist-followup"
    assert any(event.get("type") == "job_update" for event in events)
    assert not any(event.get("type") == "assistant_followup" for event in events)
