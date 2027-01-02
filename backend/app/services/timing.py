"""Per-tool latency logging."""

from __future__ import annotations

import logging
import time
from collections.abc import Callable
from functools import wraps
from typing import TypeVar

logger = logging.getLogger("memex.v2.tools")
F = TypeVar("F", bound=Callable)


def timed_tool(fn: F) -> F:
    @wraps(fn)
    def wrapper(*args, **kwargs):
        start = time.perf_counter()
        try:
            return fn(*args, **kwargs)
        finally:
            ms = (time.perf_counter() - start) * 1000
            logger.info("tool=%s latency_ms=%.2f", fn.__name__, ms)
            from app.services.phase_timing import log_phase

            fields: dict[str, object] = {}
            if args:
                ctx = args[0]
                if hasattr(ctx, "project_id"):
                    fields["project_id"] = getattr(ctx, "project_id", None)
                if hasattr(ctx, "thread_id"):
                    fields["thread_id"] = getattr(ctx, "thread_id", None)
            log_phase("tool", fn.__name__, ms, **fields)

    return wrapper  # type: ignore[return-value]
