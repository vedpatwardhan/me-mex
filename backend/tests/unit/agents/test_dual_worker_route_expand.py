from app.agents.dispatch_materializer import materialize_dispatches
from app.agents.supervisor_plan_contract import (
    reconcile_primary_worker_dispatch_tasks,
    structural_expand_dual_worker_from_route_targets,
)
from app.llm.schemas import DispatchTask, WorkerRoute


def test_reconcile_prepends_intradoc_when_supervisor_lists_link_only():
    decision = WorkerRoute(
        worker="intradoc",
        intent="source_analysis",
        dispatch=True,
        source_field="paper",
        source_reference="https://arxiv.org/pdf/2610.38568",
        dispatch_tasks=[
            DispatchTask(
                worker="link",
                intent="link",
                dispatch=True,
                target_ids=["genesis_global"],
            )
        ],
    )
    out = reconcile_primary_worker_dispatch_tasks(decision)
    workers = [t.worker for t in out.dispatch_tasks or []]
    assert workers == ["intradoc", "link"]


def test_expand_dock_singleton_graph_candidate_without_supervisor_targets():
    decision = WorkerRoute(
        worker="gist",
        intent="source_summary",
        dispatch=True,
        source_field="paper",
        source_reference="https://arxiv.org/pdf/2610.38568",
    )
    ctx = {
        "dock_turn": True,
        "graph_candidates": [
            {"id": "genesis_global", "title": "Genesis", "node_kind": "CONCEPT_M"},
        ],
    }
    out = structural_expand_dual_worker_from_route_targets(decision, ctx)
    assert len(out.dispatch_tasks) == 2
    assert out.dispatch_tasks[1].defer is True
    assert out.dispatch_tasks[1].target_ids == ["genesis_global"]


def test_expand_when_supervisor_sets_target_ids_on_gist_route():
    decision = WorkerRoute(
        worker="gist",
        intent="source_summary",
        dispatch=True,
        source_field="paper",
        source_reference="https://arxiv.org/pdf/2610.38568",
        target_ids=["genesis_global"],
    )
    ctx = {
        "graph_candidates": [
            {"id": "genesis_global", "title": "Genesis", "node_kind": "CONCEPT_M"},
        ],
    }
    out = structural_expand_dual_worker_from_route_targets(decision, ctx)
    assert len(out.dispatch_tasks) == 2
    wired = materialize_dispatches(
        out,
        effective_text="summary and link",
        custom_fields={"paper": decision.source_reference},
        session_jobs={},
        dispatch_allowed=True,
    )
    assert wired.decisions[1].defer is True
    keys = wired.decisions[1].after_affinity_keys or []
    assert keys and keys[0].startswith("gist:")
