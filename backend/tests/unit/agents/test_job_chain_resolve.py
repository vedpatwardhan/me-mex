from app.agents.job_chain_resolve import (
    infer_blockers_from_utterance,
    resolve_blocked_by_job_ids,
    should_create_pending_job,
)
from app.llm.schemas import WorkerRoute


def test_infer_blockers_single_running_gist():
    jobs = [{"job_id": "j1", "status": "running", "worker": "gist"}]
    ids = infer_blockers_from_utterance("link this after the gist finishes", jobs)
    assert ids == ["j1"]


def test_resolve_after_affinity_by_worker_name():
    jobs = [{"job_id": "j1", "status": "running", "worker": "gist", "affinity_key": "gist:proj"}]
    route = WorkerRoute(
        worker="link",
        intent="link",
        dispatch=True,
        defer=True,
        after_affinity_keys=["gist"],
    )
    blockers = resolve_blocked_by_job_ids(route, jobs)
    assert blockers == ["j1"]


def test_should_create_pending_defer_or_blockers():
    route = WorkerRoute(worker="link", intent="link", dispatch=True, defer=True)
    assert should_create_pending_job(route, []) is True
    assert (
        should_create_pending_job(WorkerRoute(worker="link", intent="link", dispatch=True), ["j1"])
        is True
    )
    assert (
        should_create_pending_job(WorkerRoute(worker="link", intent="link", dispatch=True), [])
        is False
    )
