from app.agents.session import session_plane
from app.services.checkpoints import JsonCheckpointStore


def test_project_scope_done_schedules_completion_turn(project, tmpdir_checkpoint, monkeypatch):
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
    events: list[dict] = []
    monkeypatch.setattr(
        session_plane,
        "publish_session_event",
        lambda _thread_id, event: events.append(event),
    )

    thread_id = "scope-followup-test"
    session_plane.observer_ingest_job(
        project_id=project.id,
        thread_id=thread_id,
        job={
            "job_id": "job-scope-1",
            "worker": "project_scope",
            "kind": "project_scope",
            "label": "Define robotics scope",
            "status": "done",
            "thread_id": thread_id,
            "project_id": project.id,
        },
        worker_output={
            "reply": "Project scope updated.",
            "scope_committed": True,
            "graph_write": True,
            "proposal_preview": "Robotics manipulation research.",
        },
    )

    assert len(scheduled) == 1
    assert scheduled[0]["worker_output"].get("scope_committed") is True
    assert not any(event.get("type") == "assistant_followup" for event in events)


def test_link_done_schedules_completion_turn(project, tmpdir_checkpoint, monkeypatch):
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
    events: list[dict] = []
    monkeypatch.setattr(
        session_plane,
        "publish_session_event",
        lambda _thread_id, event: events.append(event),
    )

    thread_id = "link-followup-test"
    session_plane.observer_ingest_job(
        project_id=project.id,
        thread_id=thread_id,
        job={
            "job_id": "job-link-1",
            "worker": "link",
            "kind": "link",
            "label": "Connect ROOT",
            "status": "done",
            "thread_id": thread_id,
            "project_id": project.id,
        },
        worker_output={"reply": "Linked.", "graph_write": True},
    )

    assert len(scheduled) == 1
    assert scheduled[0]["job"]["worker"] == "link"
