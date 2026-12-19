"""In-process fetch + document_structure cache keyed by URL / content_hash."""

from __future__ import annotations

import threading
from typing import Any

_lock = threading.Lock()
_fetch_by_url: dict[str, dict[str, Any]] = {}
_structure_by_hash: dict[str, dict[str, Any]] = {}


def get_fetch(url: str) -> dict[str, Any] | None:
    """Return a shallow copy of cached fetch payload for ``url``, or None."""
    with _lock:
        row = _fetch_by_url.get(url)
        return dict(row) if row else None


def set_fetch(url: str, payload: dict[str, Any]) -> None:
    """Store fetch result for ``url`` (thread-safe in-process cache)."""
    with _lock:
        _fetch_by_url[url] = dict(payload)


def get_structure(content_hash: str) -> dict[str, Any] | None:
    """Return cached document-structure artifact by cache key/hash, or None."""
    with _lock:
        row = _structure_by_hash.get(content_hash)
        return dict(row) if row else None


def set_structure(content_hash: str, artifact: dict[str, Any]) -> None:
    """Persist a document-structure artifact under ``content_hash`` key."""
    with _lock:
        _structure_by_hash[content_hash] = dict(artifact)


def clear_caches() -> None:
    """Drop all in-memory fetch and structure cache entries."""
    with _lock:
        _fetch_by_url.clear()
        _structure_by_hash.clear()
