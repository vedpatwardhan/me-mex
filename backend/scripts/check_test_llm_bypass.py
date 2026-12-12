"""Fail if agent tests stub LLM routing while CHAT_LLM_MODE is live (same logic as pytest plugin)."""

from __future__ import annotations

import os
import sys
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

os.environ.setdefault("TESTING", "1")

from tests.llm_bypass_scan import (
    format_marker_violation,
    format_violation,
    scan_all_tests,
    scan_colab_markers,
    scan_should_enforce,
)


def main() -> int:
    from app.config import settings

    if not scan_should_enforce(
        chat_llm_mode=settings.CHAT_LLM_MODE,
        decision_scorer_mode=settings.DECISION_SCORER_MODE,
    ):
        print(
            f"check_test_llm_bypass: skipped (CHAT_LLM_MODE={settings.CHAT_LLM_MODE!r})",
            file=sys.stderr,
        )
        return 0
    violations = scan_all_tests()
    marker_violations = scan_colab_markers()
    if violations:
        for v in violations:
            print(format_violation(v), file=sys.stderr)
        return 1
    if marker_violations:
        for v in marker_violations:
            print(format_marker_violation(v), file=sys.stderr)
        return 1
    print("check_test_llm_bypass: OK")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
