"""Structured latency logs for ingest / worker pipelines."""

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
    extras = " ".join(f"{key}={value}" for key, value in sorted(fields.items()))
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
            **fields,
        }
    )
