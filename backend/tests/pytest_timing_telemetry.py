"""Per-test duration telemetry for pytest (including pytest-xdist workers)."""

from __future__ import annotations

import csv
import json
import os
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

BACKEND_DIR = Path(__file__).resolve().parent.parent
DEFAULT_REPORT_DIR = BACKEND_DIR / "reports" / "pytest"
RUNTIME_ROOT = BACKEND_DIR / "data" / "pytest_runtime"


def _worker_label() -> str:
    return os.environ.get("PYTEST_XDIST_WORKER") or "master"


def _is_xdist_worker(config: pytest.Config) -> bool:
    return getattr(config, "workerinput", None) is not None


def pytest_addoption(parser: pytest.Parser) -> None:
    parser.addoption(
        "--timing-report-dir",
        action="store",
        default=None,
        help="Merged JSON/CSV timing reports (default: backend/reports/pytest)",
    )


def pytest_configure(config: pytest.Config) -> None:
    report_dir = config.getoption("--timing-report-dir") or DEFAULT_REPORT_DIR
    config._timing_report_dir = Path(report_dir)  # type: ignore[attr-defined]
    config._timing_report_dir.mkdir(parents=True, exist_ok=True)  # type: ignore[attr-defined]
    config._timing_session_started_at = datetime.now(UTC).isoformat()  # type: ignore[attr-defined]
    config._timing_wall_start = time.perf_counter()  # type: ignore[attr-defined]
    config._timing_worker = _worker_label()  # type: ignore[attr-defined]
    config._timing_accum: dict[str, dict[str, Any]] = {}  # type: ignore[attr-defined]

    worker_runtime = RUNTIME_ROOT / config._timing_worker  # type: ignore[attr-defined]
    worker_runtime.mkdir(parents=True, exist_ok=True)
    jsonl_path = worker_runtime / "test_timings.jsonl"
    config._timing_jsonl_path = jsonl_path  # type: ignore[attr-defined]
    jsonl_path.write_text("", encoding="utf-8")


@pytest.hookimpl(hookwrapper=True)
def pytest_runtest_makereport(item: pytest.Item, call: pytest.CallInfo[Any]):
    outcome = yield
    rep = outcome.get_result()
    config = item.config
    bucket = config._timing_accum.setdefault(  # type: ignore[attr-defined]
        item.nodeid,
        {
            "nodeid": item.nodeid,
            "worker": config._timing_worker,  # type: ignore[attr-defined]
        },
    )
    bucket[f"duration_{rep.when}"] = round(rep.duration, 6)
    if rep.when == "call":
        bucket["outcome"] = rep.outcome
    if rep.when == "teardown":
        setup = float(bucket.get("duration_setup") or 0.0)
        body = float(bucket.get("duration_call") or 0.0)
        teardown = float(bucket.get("duration_teardown") or 0.0)
        bucket["duration_total"] = round(setup + body + teardown, 6)
        line = json.dumps(bucket, sort_keys=True)
        with config._timing_jsonl_path.open("a", encoding="utf-8") as fh:  # type: ignore[attr-defined]
            fh.write(line + "\n")


def _load_jsonl_records() -> list[dict[str, Any]]:
    records: list[dict[str, Any]] = []
    if not RUNTIME_ROOT.is_dir():
        return records
    for path in sorted(RUNTIME_ROOT.glob("*/test_timings.jsonl")):
        text = path.read_text(encoding="utf-8").strip()
        if not text:
            continue
        for line in text.splitlines():
            records.append(json.loads(line))
    return records


def _write_merged_reports(config: pytest.Config, exitstatus: int) -> None:
    report_dir: Path = config._timing_report_dir  # type: ignore[attr-defined]
    records = _load_jsonl_records()
    records.sort(key=lambda r: float(r.get("duration_total") or 0.0), reverse=True)

    wall_s = round(time.perf_counter() - config._timing_wall_start, 3)  # type: ignore[attr-defined]
    meta = {
        "started_at_utc": config._timing_session_started_at,  # type: ignore[attr-defined]
        "finished_at_utc": datetime.now(UTC).isoformat(),
        "wall_seconds": wall_s,
        "exitstatus": exitstatus,
        "test_count": len(records),
        "workers": sorted({str(r.get("worker") or "master") for r in records}),
    }

    json_path = report_dir / "timings-last.json"
    csv_path = report_dir / "timings-last.csv"
    meta_path = report_dir / "run-meta-last.json"

    payload = {"meta": meta, "tests": records}
    json_path.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    meta_path.write_text(json.dumps(meta, indent=2), encoding="utf-8")

    fieldnames = [
        "nodeid",
        "worker",
        "outcome",
        "duration_setup",
        "duration_call",
        "duration_teardown",
        "duration_total",
    ]
    with csv_path.open("w", encoding="utf-8", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=fieldnames, extrasaction="ignore")
        writer.writeheader()
        for row in records:
            writer.writerow(row)


def pytest_sessionfinish(session: pytest.Session, exitstatus: int) -> None:
    config = session.config
    if _is_xdist_worker(config):
        return
    _write_merged_reports(config, exitstatus)
