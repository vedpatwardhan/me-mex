from app.agents.job_chain_resolve import (
    augment_link_chain_route,
    link_route_awaits_predecessor_root,
    resolve_blocked_by_job_ids,
    should_create_pending_job,
)
from app.llm.schemas import WorkerRoute


def test_link_route_awaits_predecessor_root():
    assert link_route_awaits_predecessor_root(
        WorkerRoute(worker="link", intent="link", dispatch=True, defer=True)
    )
    assert link_route_awaits_predecessor_root(
        WorkerRoute(
            worker="link",
            intent="link",
            dispatch=True,
            after_job_ids=["job_1"],
        )
    )
    assert not link_route_awaits_predecessor_root(
        WorkerRoute(worker="link", intent="link", dispatch=True)
    )


def test_resolve_ignores_unknown_after_job_ids_and_falls_back_to_running_gist():
    jobs = [{"job_id": "g-real", "status": "running", "worker": "gist", "affinity_key": "gist:p"}]
    route = WorkerRoute(
        worker="link",
        intent="link",
        dispatch=True,
        defer=True,
        after_job_ids=["job_hallucinated"],
    )
    blockers = resolve_blocked_by_job_ids(route, jobs)
    assert blockers == ["g-real"]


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


def test_augment_link_waits_on_inflight_gist_without_root():
    jobs = [{"job_id": "g1", "status": "running", "worker": "gist"}]
    route = WorkerRoute(worker="link", intent="link", dispatch=True, target_ids=["hub_1"])
    out = augment_link_chain_route(route, jobs)
    assert out.defer is True
    assert out.after_job_ids == ["g1"]


def test_augment_link_skips_when_root_id_set():
    jobs = [{"job_id": "g1", "status": "running", "worker": "gist"}]
    route = WorkerRoute(
        worker="link",
        intent="link",
        dispatch=True,
        root_id="paper_root",
        target_ids=["hub_1"],
    )
    out = augment_link_chain_route(route, jobs)
    assert out.defer is not True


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
