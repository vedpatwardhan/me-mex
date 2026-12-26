from app.agents.turn.completion_turn import should_schedule_completion_turn


def test_completion_turn_not_scheduled_for_running_or_pending():
    assert should_schedule_completion_turn({"status": "pending"}) is False
    assert should_schedule_completion_turn({"status": "running"}) is False
    assert should_schedule_completion_turn({"status": "paused"}) is False


def test_completion_turn_scheduled_for_terminal_statuses():
    for status in ("done", "error", "awaiting_approval", "cancelled"):
        assert should_schedule_completion_turn({"status": status}) is True
