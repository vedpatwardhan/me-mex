import json
import logging

from app.config import settings
from app.services.app_logging import configure_memex_logging
from app.services.phase_timing import log_phase


def test_memex_pipeline_logs_to_stderr(caplog):
    configure_memex_logging()
    with caplog.at_level(logging.INFO, logger="memex.v2.pipeline"):
        logging.getLogger("memex.v2.pipeline").info(
            "pipeline worker=gist phase=test latency_ms=1.00",
        )
    assert any("pipeline worker=gist" in record.message for record in caplog.records)


def test_log_phase_persists_jsonl(monkeypatch, tmp_path):
    monkeypatch.setattr(settings, "PIPELINE_METRICS_ENABLED", True)
    monkeypatch.setenv("PIPELINE_METRICS_DIR", str(tmp_path))
    log_phase("fetch", "download", 12.5, char_count=100, content_hash="abc")
    files = list(tmp_path.glob("*.jsonl"))
    assert len(files) == 1
    row = json.loads(files[0].read_text(encoding="utf-8").strip())
    assert row["worker"] == "fetch"
    assert row["phase"] == "download"
    assert row["latency_ms"] == 12.5
    assert row["char_count"] == 100
    assert "timestamp" in row


def test_log_phase_merges_turn_correlation(monkeypatch, tmp_path):
    from app.services import llm_tracer

    monkeypatch.setattr(settings, "PIPELINE_METRICS_ENABLED", True)
    monkeypatch.setenv("PIPELINE_METRICS_DIR", str(tmp_path))
    llm_tracer._turn_id.set("turn_test")
    llm_tracer._thread_id.set("thread_test")
    llm_tracer._project_id.set("proj_test")
    try:
        log_phase("turn_graph", "supervisor_route", 5.0)
    finally:
        llm_tracer.llm_tracer.clear_turn_context()
    files = list(tmp_path.glob("*.jsonl"))
    row = json.loads(files[0].read_text(encoding="utf-8").strip())
    assert row["turn_id"] == "turn_test"
    assert row["thread_id"] == "thread_test"
    assert row["project_id"] == "proj_test"


def test_message_chars_counts_prompt_size():
    from app.services.phase_timing import message_chars

    n = message_chars([{"role": "user", "content": "ab"}, {"role": "system", "content": "cde"}])
    assert n == 5
