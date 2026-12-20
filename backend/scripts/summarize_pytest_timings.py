"""Print a human-readable summary from timings-last.json or junit-last.xml."""

from __future__ import annotations

import argparse
import json
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parent.parent
DEFAULT_DIR = BACKEND_DIR / "reports" / "pytest"


def _from_json(path: Path) -> tuple[dict, list[dict]]:
    data = json.loads(path.read_text(encoding="utf-8"))
    if isinstance(data, dict) and "tests" in data:
        return data.get("meta") or {}, list(data["tests"])
    if isinstance(data, list):
        return {}, data
    raise ValueError(f"Unexpected JSON shape: {path}")


def _from_junit(path: Path) -> tuple[dict, list[dict]]:
    root = ET.parse(path).getroot()
    meta = {"source": str(path), "wall_seconds": root.attrib.get("time")}
    rows: list[dict] = []
    for case in root.iter("testcase"):
        nodeid = case.attrib.get("classname", "") + "::" + case.attrib.get("name", "")
        if case.attrib.get("classname"):
            nodeid = f"{case.attrib['classname']}::{case.attrib['name']}"
        else:
            nodeid = case.attrib.get("name", "")
        duration = float(case.attrib.get("time") or 0.0)
        outcome = "passed"
        if case.find("failure") is not None:
            outcome = "failed"
        elif case.find("error") is not None:
            outcome = "error"
        elif case.find("skipped") is not None:
            outcome = "skipped"
        rows.append(
            {
                "nodeid": nodeid,
                "duration_call": duration,
                "duration_total": duration,
                "outcome": outcome,
            }
        )
    rows.sort(key=lambda r: float(r.get("duration_total") or 0.0), reverse=True)
    return meta, rows


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--report-dir",
        type=Path,
        default=DEFAULT_DIR,
        help="Directory containing timings-last.json",
    )
    parser.add_argument(
        "-n",
        "--top",
        type=int,
        default=40,
        help="Number of slowest tests to print (0 = all)",
    )
    args = parser.parse_args()
    report_dir: Path = args.report_dir

    json_path = report_dir / "timings-last.json"
    junit_path = report_dir / "junit-last.xml"

    if json_path.is_file():
        meta, rows = _from_json(json_path)
    elif junit_path.is_file():
        meta, rows = _from_junit(junit_path)
    else:
        print(f"No report found under {report_dir}", file=sys.stderr)
        return 1

    if meta:
        print("Run meta:")
        for key in sorted(meta):
            print(f"  {key}: {meta[key]}")
        print()

    limit = len(rows) if args.top == 0 else min(args.top, len(rows))
    print(f"Slowest tests (top {limit} of {len(rows)}):")
    print(f"{'seconds':>10}  {'outcome':<8}  nodeid")
    print("-" * 80)
    for row in rows[:limit]:
        total = float(row.get("duration_total") or row.get("duration_call") or 0.0)
        outcome = row.get("outcome", "?")
        nodeid = row.get("nodeid", "?")
        print(f"{total:10.2f}  {outcome:<8}  {nodeid}")

    csv_path = report_dir / "timings-last.csv"
    if csv_path.is_file():
        print()
        print(f"Full table: {csv_path}")
    print(f"Full JSON: {json_path if json_path.is_file() else junit_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
