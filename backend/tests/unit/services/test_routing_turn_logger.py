import json

from app.services.routing_turn_logger import (
    append_routing_turn,
    build_routing_turn_record,
    supervisor_prompt_bundle_hash,
)


def test_append_disabled_writes_nothing(monkeypatch, tmp_path):
    monkeypatch.setenv("ROUTING_TURN_LOG_DIR", str(tmp_path))
    monkeypatch.setattr("app.config.settings.ROUTING_TURN_LOG_ENABLED", False)
    assert append_routing_turn({"turn_id": "turn_x"}) is None
    assert list(tmp_path.glob("*.jsonl")) == []


def test_append_enabled_writes_jsonl(monkeypatch, tmp_path):
    monkeypatch.setenv("ROUTING_TURN_LOG_DIR", str(tmp_path))
    monkeypatch.setattr("app.config.settings.ROUTING_TURN_LOG_ENABLED", True)
    path = append_routing_turn({"turn_id": "turn_abc", "thread_id": "t1"})
    assert path is not None
    lines = path.read_text(encoding="utf-8").strip().splitlines()
    assert len(lines) == 1
    assert json.loads(lines[0])["turn_id"] == "turn_abc"


def test_build_record_truncates_raw_text(monkeypatch):
    monkeypatch.setattr("app.config.settings.ROUTING_TURN_RAW_TEXT_MAX_CHARS", 4)
    monkeypatch.setattr(
        "app.services.routing_turn_logger.llm_tracer.get_session_id",
        lambda: "sess_test",
    )
    record = build_routing_turn_record(
        turn_state={
            "turn_context": {
                "custom_fields": {"raw_text": "abcdefgh"},
                "project_scope_status": "committed",
            },
            "supervisor_decision": {"tasks": []},
            "materialized_decisions": [],
        },
        project_id="proj_1",
        thread_id="th",
        turn_id="turn_1",
        user_text="hi",
    )
    assert record["custom_fields"]["raw_text"] == "abcd"
    assert record["custom_fields"].get("raw_text_truncated") is True
    assert record["prompt_bundle_hash"] == supervisor_prompt_bundle_hash()
