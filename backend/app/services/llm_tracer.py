import datetime
import inspect
import json
import os
import threading
import time
from contextvars import ContextVar
from pathlib import Path
from typing import Any

# Context variable to track active trace session per request / async task
_current_session_id: ContextVar[str | None] = ContextVar("current_session_id", default=None)
_current_step_counter: ContextVar[int] = ContextVar("current_step_counter", default=0)
_turn_id: ContextVar[str | None] = ContextVar("llm_tracer_turn_id", default=None)
_thread_id: ContextVar[str | None] = ContextVar("llm_tracer_thread_id", default=None)
_project_id: ContextVar[str | None] = ContextVar("llm_tracer_project_id", default=None)
_turn_kind: ContextVar[str | None] = ContextVar("llm_tracer_turn_kind", default=None)
_job_id: ContextVar[str | None] = ContextVar("llm_tracer_job_id", default=None)
_parent_turn_id: ContextVar[str | None] = ContextVar("llm_tracer_parent_turn_id", default=None)


def pipeline_correlation_fields() -> dict[str, str]:
    """Ids for ``pipeline_metrics`` rows on the active turn or job."""
    out: dict[str, str] = {}
    if turn_id := _turn_id.get():
        out["turn_id"] = turn_id
    if thread_id := _thread_id.get():
        out["thread_id"] = thread_id
    if project_id := _project_id.get():
        out["project_id"] = project_id
    if turn_kind := _turn_kind.get():
        out["turn_kind"] = turn_kind
    if job_id := _job_id.get():
        out["job_id"] = job_id
    if parent_turn_id := _parent_turn_id.get():
        out["parent_turn_id"] = parent_turn_id
    return out


def llm_provenance() -> str:
    """``production`` vs ``test`` for training export filters."""
    import os

    return "test" if os.getenv("TESTING") == "1" else "production"


# Process-wide sequence counter and lock per session for thread-safe monotonic numbering
_session_step_lock = threading.Lock()
_session_step_counters: dict[str, int] = {}
_latest_active_session_id: str | None = None

BASE_TRACE_DIR = Path(
    os.getenv(
        "ME_MEX_TRACE_DIR",
        Path(__file__).resolve().parent.parent.parent / "logs" / "llm_traces",
    )
)


class LLMTracer:
    """
    Local JSON-based LLM Call Tracer.
    Records complete input prompts, structured output schemas, raw responses,
    durations, and caller metadata to local disk for offline inspection and debugging.
    """

    def __init__(self, base_dir: Path = BASE_TRACE_DIR):
        self.base_dir = base_dir

    def start_session(self, session_prefix: str = "session") -> str:
        """Starts a new trace session and resets step counter for the current context."""
        global _latest_active_session_id
        timestamp_str = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
        session_id = f"{session_prefix}_{timestamp_str}_{int(time.time() * 1000) % 10000:04d}"
        _current_session_id.set(session_id)
        _current_step_counter.set(0)
        with _session_step_lock:
            _session_step_counters[session_id] = 0
            _latest_active_session_id = session_id
        return session_id

    def set_turn_context(
        self,
        *,
        turn_id: str,
        thread_id: str,
        project_id: str,
        turn_kind: str = "dock",
    ) -> str:
        """Bind dock/completion turn ids to subsequent trace files (observability only)."""
        _turn_id.set(turn_id)
        _thread_id.set(thread_id)
        _project_id.set(project_id)
        _turn_kind.set(turn_kind)
        return self.start_session(session_prefix=turn_id)

    def clear_turn_context(self) -> None:
        """Clear turn binding after a turn finishes."""
        _turn_id.set(None)
        _thread_id.set(None)
        _project_id.set(None)
        _turn_kind.set(None)
        _job_id.set(None)
        _parent_turn_id.set(None)

    def set_job_context(
        self,
        job_id: str,
        *,
        parent_turn_id: str | None,
        thread_id: str,
        project_id: str,
    ) -> str:
        """Bind background worker thread traces to parent turn + job (observability only)."""
        _job_id.set(job_id)
        _parent_turn_id.set(parent_turn_id)
        _thread_id.set(thread_id)
        _project_id.set(project_id)
        _turn_kind.set("job")
        if parent_turn_id:
            _turn_id.set(parent_turn_id)
        prefix = f"{parent_turn_id}_{job_id}" if parent_turn_id else job_id
        return self.start_session(session_prefix=prefix.replace(":", "_"))

    def clear_job_context(self) -> None:
        """Clear job-only bindings after worker thread finishes."""
        _job_id.set(None)
        _parent_turn_id.set(None)

    def get_session_step_count(self) -> int:
        """Steps logged in the current trace session (for turn ledger metadata)."""
        sid = _current_session_id.get()
        if not sid:
            return 0
        with _session_step_lock:
            return int(_session_step_counters.get(sid, 0))

    def get_session_id(self) -> str:
        """Retrieves or auto-initializes the current session ID."""
        sid = _current_session_id.get()
        if not sid:
            with _session_step_lock:
                sid = _latest_active_session_id
            if sid:
                _current_session_id.set(sid)
            else:
                sid = self.start_session("default")
        return sid

    def _resolve_caller(self, caller: str | None) -> str:
        """Fallback to inspect call stack if caller was not explicitly provided."""
        if caller:
            return caller

        try:
            stack = inspect.stack()
            # Traverse frames backwards skipping tracer and gateway frames
            for frame_info in stack[2:]:
                fn = frame_info.function
                file_name = Path(frame_info.filename).name
                if file_name in ("llm_tracer.py", "llm_gateway.py"):
                    continue
                cls_name = None
                if "self" in frame_info.frame.f_locals:
                    cls_name = frame_info.frame.f_locals["self"].__class__.__name__
                if cls_name:
                    return f"{cls_name}.{fn}"
                return f"{file_name}:{fn}"
        except (AttributeError, IndexError, KeyError, TypeError, ValueError):
            pass

        return "unknown_caller"

    def log_call(
        self,
        caller: str | None,
        model: str,
        messages: list[dict[str, Any]],
        duration_seconds: float,
        temperature: float,
        max_tokens: int,
        response_raw: str | None = None,
        response_parsed: Any | None = None,
        response_model_name: str | None = None,
        attempts: int = 1,
        status: str = "SUCCESS",
        error: str | None = None,
        prompt_tokens: int | None = None,
        completion_tokens: int | None = None,
        finish_reason: str | None = None,
    ) -> Path | None:
        """
        Writes a full-payload trace JSON file and appends an entry to index.jsonl.
        Guaranteed fail-safe: disk I/O errors never raise to the caller.
        """
        try:
            from app.config import settings
            from app.services.llm_task_catalog import lookup_task_spec
            from app.services.phase_timing import log_llm_pipeline_metric
            from app.services.prompt_bundle_hashes import prompt_bundle_hashes_for_task

            resolved_caller = self._resolve_caller(caller)
            task_spec = lookup_task_spec(resolved_caller)

            def _emit_pipeline_metric() -> None:
                log_llm_pipeline_metric(
                    task_id=task_spec.task_id,
                    caller=resolved_caller,
                    model=model,
                    latency_ms=float(duration_seconds) * 1000,
                    max_tokens=max_tokens,
                    messages=messages,
                    response_raw=response_raw,
                    status=status,
                    attempts=attempts,
                    prompt_tokens=prompt_tokens,
                    completion_tokens=completion_tokens,
                    finish_reason=finish_reason,
                )

            if not settings.LLM_TRACE_LOG_ENABLED:
                _emit_pipeline_metric()
                return None

            session_id = self.get_session_id()

            # Monotonically increment step counter across threads within the session
            with _session_step_lock:
                current_val = _session_step_counters.get(session_id, 0) + 1
                _session_step_counters[session_id] = current_val
                step_idx = current_val
            _current_step_counter.set(step_idx)

            date_str = datetime.datetime.now().strftime("%Y-%m-%d")
            session_dir = self.base_dir / "runs" / date_str / session_id
            session_dir.mkdir(parents=True, exist_ok=True)

            # Sanitize caller for filename
            clean_caller = "".join(
                c if (c.isalnum() or c in "._-[]") else "_" for c in resolved_caller
            )
            trace_filename = f"{step_idx:02d}_{clean_caller}.json"
            trace_path = session_dir / trace_filename

            job_id = _job_id.get()
            parent_turn_id = _parent_turn_id.get()
            turn_id = _turn_id.get()
            trace_session_id = f"{turn_id}:{job_id}" if turn_id and job_id else session_id
            import os

            build_id = os.getenv("GIT_SHA") or os.getenv("ME_MEX_BUILD_ID")
            turn_ctx = {
                k: v
                for k, v in {
                    "turn_id": turn_id,
                    "thread_id": _thread_id.get(),
                    "project_id": _project_id.get(),
                    "turn_kind": _turn_kind.get(),
                    "job_id": job_id,
                    "parent_turn_id": parent_turn_id,
                }.items()
                if v
            }
            trace_data = {
                "trace_id": f"trace_{int(time.time() * 1000)}_{step_idx:02d}",
                "session_id": session_id,
                "trace_session_id": trace_session_id,
                "step_index": step_idx,
                **turn_ctx,
                "task_id": task_spec.task_id,
                "response_kind": task_spec.response_kind,
                "response_schema": task_spec.response_schema,
                "prompt_bundle_hashes": prompt_bundle_hashes_for_task(task_spec),
                "provenance": llm_provenance(),
                "git_sha": build_id,
                "caller": resolved_caller,
                "model": model,
                "temperature": temperature,
                "max_tokens": max_tokens,
                "response_model": response_model_name,
                "timestamp": time.time(),
                "duration_seconds": round(duration_seconds, 3),
                "status": status,
                "attempts": attempts,
                "request": {
                    "messages": messages,
                },
                "response": {
                    "raw_text": response_raw,
                    "parsed": response_parsed,
                },
                "error": error,
            }
            if prompt_tokens is not None or completion_tokens is not None or finish_reason:
                trace_data["usage"] = {
                    k: v
                    for k, v in {
                        "prompt_tokens": prompt_tokens,
                        "completion_tokens": completion_tokens,
                        "finish_reason": finish_reason,
                    }.items()
                    if v is not None
                }

            with open(trace_path, "w", encoding="utf-8") as f:
                json.dump(trace_data, f, indent=2, default=str)

            # Append to master index.jsonl
            index_path = self.base_dir / "index.jsonl"
            index_entry = {
                "timestamp": trace_data["timestamp"],
                "session_id": session_id,
                "trace_session_id": trace_session_id,
                "step_index": step_idx,
                **turn_ctx,
                "task_id": task_spec.task_id,
                "response_schema": task_spec.response_schema,
                "prompt_bundle_hashes": trace_data["prompt_bundle_hashes"],
                "provenance": trace_data["provenance"],
                "git_sha": build_id,
                "caller": resolved_caller,
                "model": model,
                "duration_seconds": trace_data["duration_seconds"],
                "status": status,
                "file_path": str(trace_path.relative_to(self.base_dir)),
            }
            with open(index_path, "a", encoding="utf-8") as f:
                f.write(json.dumps(index_entry) + "\n")

            _emit_pipeline_metric()
            return trace_path
        except OSError as e:
            # Completely fail-safe: never disrupt main application logic
            print(f"[LLMTracer Warning] Failed to log trace: {e}")
            return None


# Global singleton instance
llm_tracer = LLMTracer()
