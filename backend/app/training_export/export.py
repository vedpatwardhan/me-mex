"""Join turn ledger JSONL with ``llm_traces/index.jsonl``."""

from __future__ import annotations

import json
from collections.abc import Iterable
from datetime import date, datetime
from pathlib import Path
from typing import Any, Literal

from app.config import settings
from app.training_export.gates import (
    production_positive_dock,
    production_positive_trace,
    register_reverts_from_ledger,
)

GatePreset = Literal["production_positive", "none"]


def _parse_day(s: str) -> date:
    return datetime.strptime(s, "%Y-%m-%d").date()


def _ledger_paths(from_day: date, to_day: date) -> list[Path]:
    root = Path(settings.TURN_LEDGER_LOG_DIR)
    if not root.is_dir():
        return []
    out: list[Path] = []
    for path in sorted(root.glob("*.jsonl")):
        stem = path.stem
        try:
            day = _parse_day(stem)
        except ValueError:
            continue
        if from_day <= day <= to_day:
            out.append(path)
    return out


def load_jsonl(path: Path) -> list[dict[str, Any]]:
    if not path.is_file():
        return []
    rows: list[dict[str, Any]] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            rows.append(json.loads(line))
        except json.JSONDecodeError:
            continue
    return rows


def load_trace_index(trace_dir: Path | None = None) -> list[dict[str, Any]]:
    base = trace_dir or Path(
        __import__("os").getenv(
            "ME_MEX_TRACE_DIR",
            Path(__file__).resolve().parent.parent / "logs" / "llm_traces",
        )
    )
    return load_jsonl(base / "index.jsonl")


def _load_trace_body(base: Path, index_row: dict[str, Any]) -> dict[str, Any] | None:
    rel = index_row.get("file_path")
    if not rel:
        return None
    path = base / str(rel)
    if not path.is_file():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None


def build_training_rows(
    *,
    from_day: str,
    to_day: str | None = None,
    gate: GatePreset = "production_positive",
    trace_dir: Path | None = None,
) -> list[dict[str, Any]]:
    """Join trace index to dock/job context for export (offline only)."""
    start = _parse_day(from_day)
    end = _parse_day(to_day or from_day)

    ledger_rows: list[dict[str, Any]] = []
    for path in _ledger_paths(start, end):
        ledger_rows.extend(load_jsonl(path))
    register_reverts_from_ledger(ledger_rows)

    dock_by_turn = {
        str(r["turn_id"]): r
        for r in ledger_rows
        if r.get("turn_id") and r.get("record_kind") in (None, "dock", "completion")
    }
    jobs_by_id = {
        str(r["job_id"]): r
        for r in ledger_rows
        if r.get("record_kind") == "job" and r.get("job_id")
    }

    trace_base = trace_dir or Path(
        __import__("os").getenv(
            "ME_MEX_TRACE_DIR",
            Path(__file__).resolve().parent.parent / "logs" / "llm_traces",
        )
    )
    index_rows = load_trace_index(trace_base)

    out: list[dict[str, Any]] = []
    for idx_row in index_rows:
        if gate == "production_positive" and not production_positive_trace(idx_row):
            continue
        body = _load_trace_body(trace_base, idx_row)
        if not body:
            continue
        turn_id = idx_row.get("turn_id") or idx_row.get("parent_turn_id")
        dock = dock_by_turn.get(str(turn_id)) if turn_id else None
        if gate == "production_positive" and dock and not production_positive_dock(dock):
            continue
        job_id = idx_row.get("job_id")
        job_row = jobs_by_id.get(str(job_id)) if job_id else None
        messages = (body.get("request") or {}).get("messages")
        parsed = (body.get("response") or {}).get("parsed")
        out.append(
            {
                "task_id": idx_row.get("task_id") or body.get("task_id"),
                "provenance": idx_row.get("provenance"),
                "turn_id": turn_id,
                "job_id": job_id,
                "thread_id": idx_row.get("thread_id"),
                "project_id": idx_row.get("project_id"),
                "prompt_bundle_hashes": idx_row.get("prompt_bundle_hashes")
                or body.get("prompt_bundle_hashes"),
                "messages": messages,
                "target_parsed": parsed,
                "target_raw": (body.get("response") or {}).get("raw_text"),
                "git_sha": idx_row.get("git_sha") or body.get("git_sha"),
                "dock_label_hints": (dock or {}).get("label_hints"),
                "job_terminal_status": (job_row or {}).get("terminal_status"),
                "trace_file": idx_row.get("file_path"),
                "step_index": idx_row.get("step_index"),
            }
        )
    return out


def write_training_jsonl(
    rows: Iterable[dict[str, Any]],
    dest: Path,
) -> int:
    dest.parent.mkdir(parents=True, exist_ok=True)
    count = 0
    with dest.open("w", encoding="utf-8") as handle:
        for row in rows:
            handle.write(json.dumps(row, ensure_ascii=False, default=str) + "\n")
            count += 1
    return count
