from app.agents.jobs.job_chain_resolve import (
    link_route_awaits_predecessor_root,
    resolve_blocked_by_job_ids,
    should_create_pending_job,
)
from app.llm.schemas import WorkerRoute


def test_link_route_awaits_predecessor_root():
    assert link_route_awaits_predecessor_root(
        WorkerRoute(worker="link", intent="create_link", dispatch=True, defer=True)
    )
    assert link_route_awaits_predecessor_root(
        WorkerRoute(
            worker="link",
            intent="create_link",
            dispatch=True,
            after_job_ids=["job_1"],
        )
    )
    assert not link_route_awaits_predecessor_root(
        WorkerRoute(worker="link", intent="create_link", dispatch=True)
    )


def test_resolve_unknown_after_job_ids_without_affinity_returns_empty():
    jobs = [{"job_id": "g-real", "status": "running", "worker": "gist", "affinity_key": "gist:p"}]
    route = WorkerRoute(
        worker="link",
        intent="create_link",
        dispatch=True,
        defer=True,
        after_job_ids=["job_hallucinated"],
    )
    blockers = resolve_blocked_by_job_ids(route, jobs)
    assert blockers == []


def test_resolve_after_affinity_intradoc():
    jobs = [
        {
            "job_id": "j-intra",
            "status": "running",
            "worker": "intradoc",
            "affinity_key": "intradoc:p",
        }
    ]
    route = WorkerRoute(
        worker="link",
        intent="create_link",
        dispatch=True,
        defer=True,
        after_affinity_keys=["intradoc"],
    )
    assert resolve_blocked_by_job_ids(route, jobs) == ["j-intra"]


def test_resolve_after_affinity_by_worker_name():
    jobs = [{"job_id": "j1", "status": "running", "worker": "gist", "affinity_key": "gist:proj"}]
    route = WorkerRoute(
        worker="link",
        intent="create_link",
        dispatch=True,
        defer=True,
        after_affinity_keys=["gist"],
    )
    blockers = resolve_blocked_by_job_ids(route, jobs)
    assert blockers == ["j1"]


def test_should_create_pending_defer_or_blockers():
    route = WorkerRoute(worker="link", intent="create_link", dispatch=True, defer=True)
    assert should_create_pending_job(route, []) is True
    assert (
        should_create_pending_job(
            WorkerRoute(worker="link", intent="create_link", dispatch=True), ["j1"]
        )
        is True
    )
    assert (
        should_create_pending_job(
            WorkerRoute(worker="link", intent="create_link", dispatch=True), []
        )
        is False
    )
