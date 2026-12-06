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
