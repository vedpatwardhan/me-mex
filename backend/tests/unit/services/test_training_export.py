import json

from app.training_export.export import build_training_rows, write_training_jsonl


def test_export_joins_trace_to_dock(tmp_path, monkeypatch):
    ledger_dir = tmp_path / "ledger"
    ledger_dir.mkdir()
    trace_dir = tmp_path / "traces"
    (trace_dir / "runs" / "2026-01-01" / "turn_a_job_j1").mkdir(parents=True)
    trace_body = trace_dir / "runs" / "2026-01-01" / "turn_a_job_j1" / "01_Gist.json"
    trace_body.write_text(
        json.dumps(
            {
                "request": {"messages": [{"role": "user", "content": "x"}]},
                "response": {"parsed": {"title": "T"}, "raw_text": "{}"},
                "task_id": "gist.finalize",
            }
        ),
        encoding="utf-8",
    )
    rel = str(trace_body.relative_to(trace_dir))
    (trace_dir / "index.jsonl").write_text(
        json.dumps(
            {
                "timestamp": 1.0,
                "session_id": "turn_a_job_j1",
                "trace_session_id": "turn_a:job_j1",
                "step_index": 1,
                "turn_id": "turn_a",
                "job_id": "job_j1",
                "task_id": "gist.finalize",
                "provenance": "production",
                "status": "SUCCESS",
                "file_path": rel,
            }
        )
        + "\n",
        encoding="utf-8",
    )
    (ledger_dir / "2026-01-01.jsonl").write_text(
        json.dumps(
            {
                "record_kind": "dock",
                "turn_id": "turn_a",
                "provenance": "production",
                "label_hints": {"clarify": False, "aborted": False},
            }
        )
        + "\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("TURN_LEDGER_LOG_DIR", str(ledger_dir))
    rows = build_training_rows(from_day="2026-01-01", trace_dir=trace_dir)
    assert len(rows) == 1
    assert rows[0]["task_id"] == "gist.finalize"
    assert rows[0]["target_parsed"] == {"title": "T"}
    out = tmp_path / "out.jsonl"
    assert write_training_jsonl(rows, out) == 1
