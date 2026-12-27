from app.agents.turn.turn_routing_meta import (
    final_work_queue_worker,
    specialist_workers_materialized,
    turn_end_route_label,
)


def test_turn_end_route_lists_all_dispatched_specialists():
    state = {
        "materialized_decisions": [
            {"worker": "gist", "dispatch": True},
            {"worker": "link", "dispatch": True},
            {"worker": "conversation", "dispatch": False},
        ],
    }
    assert specialist_workers_materialized(state) == ["gist", "link"]
    assert turn_end_route_label(state) == "gist,link"


def test_final_work_queue_worker_is_last_planned_specialist():
    state = {
        "work_queue": [
            {"kind": "background", "worker_kind": "gist", "decision": {"worker": "gist"}},
            {"kind": "pending", "decision": {"worker": "link"}},
        ],
    }
    assert final_work_queue_worker(state) == "link"
