"""Structured latency logs for ingest / worker pipelines."""

from __future__ import annotations

import logging
from typing import Any

logger = logging.getLogger("memex.v2.pipeline")


def log_phase(worker: str, phase: str, latency_ms: float, **fields: Any) -> None:
    extras = " ".join(f"{key}={value}" for key, value in sorted(fields.items()))
    logger.info(
        "pipeline worker=%s phase=%s latency_ms=%.2f %s",
        worker,
        phase,
        latency_ms,
        extras.strip(),
    )
