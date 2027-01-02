from app.agents.turn.completion_turn import worker_completion_payload


def test_worker_completion_payload_includes_approval_type():
    payload = worker_completion_payload(
        {
            "job_id": "job_l",
            "worker": "link",
            "status": "awaiting_approval",
        },
        {
            "approval_type": "placement",
            "graph_write": False,
            "reply": "Placement options are in the dock.",
        },
    )
    assert payload["awaiting_approval"] is True
    assert payload["approval_type"] == "placement"
