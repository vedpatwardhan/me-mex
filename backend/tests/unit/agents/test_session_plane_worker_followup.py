from app.agents.session import session_plane
from app.services.checkpoints import JsonCheckpointStore


def test_project_scope_done_emits_assistant_followup(project, tmpdir_checkpoint, monkeypatch):
    monkeypatch.setattr(
        session_plane,
        "_checkpoint",
        JsonCheckpointStore(str(tmpdir_checkpoint)),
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

    followup = next(event for event in events if event.get("type") == "assistant_followup")
    assert followup["worker"] == "project_scope"
    assert "scope" in followup["text"].lower()
    assert "link" in followup["text"].lower() or "source" in followup["text"].lower()
    assert not any(event.get("type") == "proactive" for event in events)


def test_link_done_emits_assistant_followup(project, tmpdir_checkpoint, monkeypatch):
    monkeypatch.setattr(
        session_plane,
        "_checkpoint",
        JsonCheckpointStore(str(tmpdir_checkpoint)),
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

    followup = next(event for event in events if event.get("type") == "assistant_followup")
    assert followup["worker"] == "link"
    assert "graph" in followup["text"].lower()
