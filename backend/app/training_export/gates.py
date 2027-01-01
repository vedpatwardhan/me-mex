"""Label gates for training export presets."""

from __future__ import annotations

from typing import Any

_REVERTED_TURNS: set[str] = set()


def register_reverts_from_ledger(rows: list[dict[str, Any]]) -> None:
    """Collect turn ids marked reverted from ledger ``record_kind=revert`` rows."""
    _REVERTED_TURNS.clear()
    for row in rows:
        if row.get("record_kind") != "revert":
            continue
        for tid in row.get("removed_turn_ids") or []:
            if tid:
                _REVERTED_TURNS.add(str(tid))
        if row.get("turn_id"):
            _REVERTED_TURNS.add(str(row["turn_id"]))


def turn_id_reverted(turn_id: str | None) -> bool:
    return bool(turn_id) and turn_id in _REVERTED_TURNS


def production_positive_trace(index_row: dict[str, Any]) -> bool:
    """Include row as a positive training example (trace index entry)."""
    if index_row.get("provenance") == "test":
        return False
    if index_row.get("status") != "SUCCESS":
        return False
    return not turn_id_reverted(index_row.get("turn_id") or index_row.get("parent_turn_id"))


def production_positive_dock(dock_row: dict[str, Any]) -> bool:
    if dock_row.get("record_kind") not in (None, "dock", "completion"):
        return False
    if dock_row.get("provenance") == "test":
        return False
    hints = dock_row.get("label_hints") or {}
    if hints.get("aborted"):
        return False
    if hints.get("clarify"):
        return False
    return not turn_id_reverted(dock_row.get("turn_id"))
