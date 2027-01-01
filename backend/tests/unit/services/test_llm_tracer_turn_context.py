import json

from app.services.llm_tracer import LLMTracer


def test_log_call_includes_turn_context(tmp_path, monkeypatch):
    monkeypatch.setenv("ME_MEX_TRACE_DIR", str(tmp_path))
    monkeypatch.setattr("app.config.settings.LLM_TRACE_LOG_ENABLED", True)
    tracer = LLMTracer(base_dir=tmp_path)
    tracer.set_turn_context(
        turn_id="turn_ctx",
        thread_id="thread_ctx",
        project_id="proj_ctx",
        turn_kind="dock",
    )
    try:
        trace_path = tracer.log_call(
            caller="Test.caller",
            model="test-model",
            messages=[{"role": "user", "content": "hi"}],
            duration_seconds=0.01,
            temperature=0.0,
            max_tokens=10,
            response_raw="{}",
        )
        assert trace_path is not None
        data = json.loads(trace_path.read_text(encoding="utf-8"))
        assert data["turn_id"] == "turn_ctx"
        assert data["thread_id"] == "thread_ctx"
        assert data["project_id"] == "proj_ctx"
        assert data["turn_kind"] == "dock"
        assert data["session_id"].startswith("turn_ctx_")
    finally:
        tracer.clear_turn_context()


def test_log_call_skipped_when_trace_disabled(tmp_path, monkeypatch):
    monkeypatch.setenv("ME_MEX_TRACE_DIR", str(tmp_path))
    monkeypatch.setattr("app.config.settings.LLM_TRACE_LOG_ENABLED", False)
    tracer = LLMTracer(base_dir=tmp_path)
    assert (
        tracer.log_call(
            caller="Test.off",
            model="m",
            messages=[],
            duration_seconds=0.0,
            temperature=0.0,
            max_tokens=1,
        )
        is None
    )
    assert not (tmp_path / "index.jsonl").exists()


def test_job_context_on_trace(tmp_path, monkeypatch):
    monkeypatch.setenv("ME_MEX_TRACE_DIR", str(tmp_path))
    monkeypatch.setattr("app.config.settings.LLM_TRACE_LOG_ENABLED", True)
    tracer = LLMTracer(base_dir=tmp_path)
    tracer.set_job_context(
        "job_1",
        parent_turn_id="turn_parent",
        thread_id="th",
        project_id="proj",
    )
    try:
        path = tracer.log_call(
            caller="Gist.summarize",
            model="m",
            messages=[{"role": "user", "content": "hi"}],
            duration_seconds=0.01,
            temperature=0.0,
            max_tokens=10,
            response_raw="ok",
        )
        assert path is not None
        data = json.loads(path.read_text(encoding="utf-8"))
        assert data["job_id"] == "job_1"
        assert data["turn_id"] == "turn_parent"
        assert data["task_id"] == "gist.summarize"
        assert data.get("provenance")
    finally:
        tracer.clear_job_context()
