from app.agents.jobs.job_chain import (
    all_predecessors_satisfied,
    materialize_successor_context,
    predecessor_unblocks_successors,
    would_create_cycle,
)


def test_all_predecessors_satisfied_done():
    jobs = {
        "a": {"job_id": "a", "status": "done"},
        "b": {"job_id": "b", "status": "running"},
    }
    ok, _ = all_predecessors_satisfied(["a"], jobs)
    assert ok is True
    ok2, reason = all_predecessors_satisfied(["b"], jobs)
    assert ok2 is False
    assert "not done" in reason


def test_predecessor_awaiting_approval_does_not_unblock():
    assert predecessor_unblocks_successors({"status": "awaiting_approval"}) is False


def test_materialize_gist_to_link_root_id(store, project):
    pending = {
        "worker": "link",
        "dispatch_context": {"custom_fields": {}, "supervisor_decision": {}},
    }
    gist = {
        "worker": "gist",
        "output": {"result": {"root_id": "root_123"}},
    }
    ctx, err = materialize_successor_context(pending, [gist], store=store, project_id=project.id)
    assert err == ""
    assert ctx["supervisor_decision"]["root_id"] == "root_123"
    assert "root_123" in (ctx.get("selected_node_ids") or [])


def test_would_create_cycle():
    jobs = {
        "p": {"blocked_by_job_ids": ["new"]},
    }
    assert would_create_cycle(new_job_id="new", blocked_by_job_ids=["p"], jobs=jobs)


def test_empty_blockers_satisfied():
    ok, reason = all_predecessors_satisfied([], {})
    assert ok is True
    assert reason == ""
