"""Map database ids to 1-based prompt indices for structured LLM I/O."""

from __future__ import annotations


class PromptIdMapper:
    """Bidirectional mapping between Mongo ids and compact integer indices in prompts."""

    def __init__(self, prefix: str = "item"):
        self.prefix = prefix
        self._int_to_id: dict[int, str] = {}
        self._id_to_int: dict[str, int] = {}
        self._counter = 1

    def register(self, real_id: str) -> int:
        if real_id not in self._id_to_int:
            idx = self._counter
            self._counter += 1
            self._int_to_id[idx] = real_id
            self._id_to_int[real_id] = idx
        return self._id_to_int[real_id]

    def to_id(self, index: int | str | None) -> str | None:
        if index is None:
            return None
        try:
            int_key = int(index)
            return self._int_to_id.get(int_key)
        except (ValueError, TypeError):
            return None
