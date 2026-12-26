"""Same-turn registry and scoped chain blocker resolution."""

from app.agents.jobs.job_chain_resolve import resolve_chain_blockers
from app.llm.schemas import WorkerRoute


def test_same_turn_registry_matches_affinity_key_not_sibling_gist():
    route = WorkerRoute(
        worker="link",
        intent="create_link",
        dispatch=True,
        defer=True,
        after_affinity_keys=["gist:paper_a"],
    )
    same_turn = [
        {
            "job_id": "job_gist_a",
            "worker": "gist",
            "status": "running",
            "affinity_key": "gist:paper_a",
            "parent_turn_id": "turn_1",
        },
        {
            "job_id": "job_gist_b",
            "worker": "gist",
            "status": "running",
            "affinity_key": "gist:paper_b",
            "parent_turn_id": "turn_1",
        },
    ]
    blockers = resolve_chain_blockers(
        route,
        same_turn,
        same_turn_jobs=same_turn,
        parent_turn_id="turn_1",
    )
    assert blockers == ["job_gist_a"]


def test_independent_same_turn_jobs_not_chained_without_defer():
    route = WorkerRoute(worker="gist", intent="create_gist", dispatch=True)
    same_turn = [
        {"job_id": "j1", "worker": "gist", "status": "running", "affinity_key": "gist:a"},
    ]
    assert resolve_chain_blockers(route, same_turn, same_turn_jobs=same_turn) == []


def test_bare_worker_token_ambiguous_on_thread_returns_empty():
    jobs = [
        {
            "job_id": "j1",
            "status": "running",
            "worker": "gist",
            "affinity_key": "gist:one",
            "parent_turn_id": "turn_old",
        },
        {
            "job_id": "j2",
            "status": "running",
            "worker": "gist",
            "affinity_key": "gist:two",
            "parent_turn_id": "turn_old",
        },
    ]
    route = WorkerRoute(
        worker="link",
        intent="create_link",
        dispatch=True,
        defer=True,
        after_affinity_keys=["gist"],
    )
    assert resolve_blocked_by_global(route, jobs) == []


def test_parent_turn_id_scopes_bare_worker_token():
    from app.agents.jobs.job_chain_resolve import resolve_blocked_by_job_ids

    jobs = [
        {
            "job_id": "j1",
            "status": "running",
            "worker": "gist",
            "affinity_key": "gist:one",
            "parent_turn_id": "turn_a",
        },
        {
            "job_id": "j2",
            "status": "running",
            "worker": "intradoc",
            "affinity_key": "intradoc:two",
            "parent_turn_id": "turn_b",
        },
    ]
    route = WorkerRoute(
        worker="link",
        intent="create_link",
        dispatch=True,
        defer=True,
        after_affinity_keys=["intradoc"],
    )
    assert resolve_blocked_by_job_ids(route, jobs, parent_turn_id="turn_b") == ["j2"]


def resolve_blocked_by_global(route, jobs):
    from app.agents.jobs.job_chain_resolve import resolve_blocked_by_job_ids

    return resolve_blocked_by_job_ids(route, jobs)
