from app.agents.supervisor_routing_budget import resolve_link_targets_from_binding_hints
from app.llm.schemas import DispatchTask, WorkerRoute


def test_resolve_link_target_when_singleton_hub_in_graph_candidates():
    decision = WorkerRoute(
        worker="conversation",
        intent="conversation",
        dispatch=False,
        multi_action=True,
        dispatch_tasks=[
            DispatchTask(
                worker="gist", intent="source_summary", dispatch=True, source_field="paper"
            ),
            DispatchTask(worker="link", intent="link", dispatch=True, defer=True),
        ],
    )
    ctx = {
        "graph_candidates": [
            {"id": "genesis_global", "title": "Genesis", "node_kind": "CONCEPT_M"},
        ],
    }
    out = resolve_link_targets_from_binding_hints(decision, ctx)
    link = next(t for t in out.dispatch_tasks if t.worker == "link")
    assert link.target_ids == ["genesis_global"]
