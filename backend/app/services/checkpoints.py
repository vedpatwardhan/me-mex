"""JSON file checkpointer for LangGraph session state."""

from __future__ import annotations

import json
import threading
from pathlib import Path
from typing import Any

from app.config import settings

_store_lock = threading.RLock()


class JsonCheckpointStore:
    """Persist LangGraph thread checkpoints as atomic JSON files on disk.

    Each conversation ``thread_id`` maps to ``{CHECKPOINTS_DIR}/{thread_id}/latest.json``
    so agent graphs can resume supervisor state across process restarts.
    """

    def __init__(self, base_dir: str | None = None):
        """Initialize the store and ensure the checkpoint root directory exists.

        Args:
            base_dir: Optional override for ``settings.CHECKPOINTS_DIR``; used in tests.
        """
        self.base_dir = Path(base_dir or settings.CHECKPOINTS_DIR)
        self.base_dir.mkdir(parents=True, exist_ok=True)

    def _path(self, thread_id: str) -> Path:
        """Resolve the canonical checkpoint file path for a LangGraph thread.

        Args:
            thread_id: Session thread identifier (slashes sanitized for filesystem safety).

        Returns:
            Path to ``latest.json`` under the thread-specific subdirectory.
        """
        safe = thread_id.replace("/", "_")
        return self.base_dir / safe / "latest.json"

    def save(self, thread_id: str, state: dict[str, Any]) -> None:
        """Atomically write serialized graph state for a thread.

        Args:
            thread_id: LangGraph configurable ``thread_id`` for the session.
            state: Checkpoint payload (JSON-serializable dict) from the compiled graph.
        """
        with _store_lock:
            path = self._path(thread_id)
            path.parent.mkdir(parents=True, exist_ok=True)
            payload = json.dumps(state, indent=2, default=str)
            tmp = path.with_name("latest.json.tmp")
            tmp.write_text(payload)
            tmp.replace(path)

    def load(self, thread_id: str) -> dict[str, Any] | None:
        """Load the latest checkpoint for a thread, or None if missing or corrupt.

        Args:
            thread_id: LangGraph configurable ``thread_id`` for the session.

        Returns:
            Deserialized checkpoint dict, or ``None`` when no valid file exists.
            Corrupt JSON is moved to ``latest.json.bak`` before returning ``None``.
        """
        with _store_lock:
            path = self._path(thread_id)
            if not path.exists():
                return None
            try:
                return json.loads(path.read_text())
            except json.JSONDecodeError:
                backup = path.with_name("latest.json.bak")
                if path.exists():
                    path.replace(backup)
                return None

    def clear(self, thread_id: str) -> None:
        """Delete the on-disk checkpoint for a thread (e.g. after session reset).

        Args:
            thread_id: LangGraph configurable ``thread_id`` whose checkpoint should be removed.
        """
        path = self._path(thread_id)
        if path.exists():
            path.unlink()
