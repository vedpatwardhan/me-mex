"""Structured latency and context metrics for dock turns, LLM calls, ingest, and tools."""

from __future__ import annotations

import json
import logging
import threading
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from app.config import settings

logger = logging.getLogger("memex.v2.pipeline")
_lock = threading.Lock()


def message_chars(messages: list[dict[str, Any]] | None) -> int:
    """Approximate prompt size when token usage is unavailable."""
    total = 0
    for msg in messages or []:
        content = msg.get("content")
        if isinstance(content, str):
            total += len(content)
        elif content is not None:
            total += len(json.dumps(content, ensure_ascii=False))
    return total


def get_pipeline_correlation() -> dict[str, Any]:
    """Turn/job ids from the active request (llm_tracer context vars)."""
    from app.services.llm_tracer import pipeline_correlation_fields

    return pipeline_correlation_fields()


def _append_pipeline_metric(row: dict[str, Any]) -> Path | None:
    if not settings.PIPELINE_METRICS_ENABLED:
        return None
    day = datetime.now(UTC).strftime("%Y-%m-%d")
    out_dir = Path(settings.PIPELINE_METRICS_DIR)
    out_dir.mkdir(parents=True, exist_ok=True)
    path = out_dir / f"{day}.jsonl"
    line = {**row}
    line.setdefault("timestamp", datetime.now(UTC).isoformat())
    payload = json.dumps(line, ensure_ascii=False) + "\n"
    with _lock, path.open("a", encoding="utf-8") as handle:
        handle.write(payload)
    return path


def log_phase(worker: str, phase: str, latency_ms: float, **fields: Any) -> None:
    """Append one pipeline row (stderr + ``pipeline_metrics/YYYY-MM-DD.jsonl``)."""
    correlation = get_pipeline_correlation()
    merged = {**correlation, **{k: v for k, v in fields.items() if v is not None}}
    extras = " ".join(f"{key}={value}" for key, value in sorted(merged.items()))
    logger.info(
        "pipeline worker=%s phase=%s latency_ms=%.2f %s",
        worker,
        phase,
        latency_ms,
        extras.strip(),
    )
    _append_pipeline_metric(
        {
            "worker": worker,
            "phase": phase,
            "latency_ms": round(float(latency_ms), 3),
            **merged,
        }
    )


def log_llm_pipeline_metric(
    *,
    task_id: str,
    caller: str,
    model: str,
    latency_ms: float,
    max_tokens: int,
    messages: list[dict[str, Any]] | None,
    response_raw: str | None,
    status: str,
    attempts: int = 1,
    prompt_tokens: int | None = None,
    completion_tokens: int | None = None,
    finish_reason: str | None = None,
) -> None:
    """One LLM hop (sync or streamed) for pipeline_metrics."""
    log_phase(
        "llm",
        task_id or caller,
        latency_ms,
        caller=caller,
        model=model,
        max_tokens=max_tokens,
        status=status,
        attempts=attempts,
        prompt_tokens=prompt_tokens,
        completion_tokens=completion_tokens,
        prompt_chars=message_chars(messages),
        completion_chars=len(response_raw or ""),
        finish_reason=finish_reason,
    )
