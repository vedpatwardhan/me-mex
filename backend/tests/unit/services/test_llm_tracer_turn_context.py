import json

from app.services.llm_tracer import LLMTracer


def test_log_call_includes_turn_context(tmp_path, monkeypatch):
    monkeypatch.setenv("ME_MEX_TRACE_DIR", str(tmp_path))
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
