"""CLI: ``uv run python -m app.training_export.cli --from YYYY-MM-DD``."""

from __future__ import annotations

import argparse
from pathlib import Path

from app.training_export.export import build_training_rows, write_training_jsonl


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Export joinable LLM training JSONL from local logs."
    )
    parser.add_argument("--from", dest="from_day", required=True, help="Start day (YYYY-MM-DD)")
    parser.add_argument(
        "--to", dest="to_day", default=None, help="End day inclusive (default: --from)"
    )
    parser.add_argument(
        "--gate",
        choices=("production_positive", "none"),
        default="production_positive",
    )
    parser.add_argument(
        "--out",
        type=Path,
        default=None,
        help="Output JSONL path (default: logs/training_export/<from>.jsonl)",
    )
    parser.add_argument("--trace-dir", type=Path, default=None, help="Override ME_MEX_TRACE_DIR")
    args = parser.parse_args()

    rows = build_training_rows(
        from_day=args.from_day,
        to_day=args.to_day,
        gate=args.gate,
        trace_dir=args.trace_dir,
    )
    out = args.out
    if out is None:
        backend = Path(__file__).resolve().parent.parent.parent
        out = backend / "logs" / "training_export" / f"{args.from_day}.jsonl"
    n = write_training_jsonl(rows, out)
    print(f"wrote {n} rows -> {out}")


if __name__ == "__main__":
    main()
