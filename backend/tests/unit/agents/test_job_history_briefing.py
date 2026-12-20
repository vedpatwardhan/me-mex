from app.agents.session.session_plane import (
    build_session_briefing,
    list_job_history,
    upsert_job_history,
)


def test_recent_jobs_includes_cancelled_history(store, project, tmpdir_checkpoint, monkeypatch):
    from app.agents.session import session_plane
    from app.services.checkpoints import JsonCheckpointStore

    monkeypatch.setattr(session_plane, "_checkpoint", JsonCheckpointStore(str(tmpdir_checkpoint)))
    thread_id = "t-hist"
    upsert_job_history(
        thread_id,
        {
            "job_id": "job_cancelled_1",
            "worker": "intradoc",
            "status": "cancelled",
            "label": "third paper",
        },
    )
    briefing = build_session_briefing(project_id=project.id, thread_id=thread_id)
    recent = briefing.get("recent_jobs") or []
    ids = {row.get("job_id") for row in recent}
    assert "job_cancelled_1" in ids


def test_job_history_persists_blocked_by_job_ids(store, project, tmpdir_checkpoint, monkeypatch):
    from app.agents.session import session_plane
    from app.services.checkpoints import JsonCheckpointStore

    monkeypatch.setattr(session_plane, "_checkpoint", JsonCheckpointStore(str(tmpdir_checkpoint)))
    thread_id = "t-blockers"
    upsert_job_history(
        thread_id,
        {
            "job_id": "gist_1",
            "worker": "gist",
            "status": "done",
            "label": "Paper gist",
            "blocked_by_job_ids": [],
        },
    )
    upsert_job_history(
        thread_id,
        {
            "job_id": "link_1",
            "worker": "link",
            "status": "done",
            "label": "Link paper",
            "blocked_by_job_ids": ["gist_1"],
        },
    )
    rows = {r["job_id"]: r for r in list_job_history(thread_id)}
    assert rows["link_1"].get("blocked_by_job_ids") == ["gist_1"]
    assert rows["gist_1"].get("blocked_by_job_ids") == []
