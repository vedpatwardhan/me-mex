"""Ensure memex.v2 loggers reach stderr (dev-stack backend.log) under uvicorn."""

from __future__ import annotations

import logging
import sys

_CONFIGURED = False


def configure_memex_logging() -> None:
    """Attach a stderr handler to the memex.v2 logger tree.

    Uvicorn's default dictConfig sets root to WARNING with no handlers; only
    uvicorn.* loggers emit. App loggers under memex.v2 would otherwise be silent.
    """
    global _CONFIGURED
    if _CONFIGURED:
        return
    _CONFIGURED = True

    handler = logging.StreamHandler(sys.stderr)
    handler.setFormatter(
        logging.Formatter("%(levelname)s %(name)s: %(message)s"),
    )
    parent = logging.getLogger("memex.v2")
    parent.setLevel(logging.INFO)
    if not parent.handlers:
        parent.addHandler(handler)
    parent.propagate = False
