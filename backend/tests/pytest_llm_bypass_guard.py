"""Pytest plugin: collection-time LLM bypass guard + runtime monkeypatch hook."""

from __future__ import annotations

import pytest
from tests.llm_bypass_scan import (
    ROUTING_ATTR_DENY,
    WORKER_PATCH_DENY,
    format_violation,
    scan_all_tests,
    scan_should_enforce,
)


def pytest_configure(config):
    config.addinivalue_line(
        "markers",
        "live_llm: live Colab supervisor/conversation tests (no routing stubs)",
    )


def pytest_collection_finish(session):
    try:
        from app.config import settings
    except Exception:  # noqa: BLE001 — guard must not break collection if settings unavailable
        return
    if not scan_should_enforce(
        chat_llm_mode=settings.CHAT_LLM_MODE,
        decision_scorer_mode=settings.DECISION_SCORER_MODE,
    ):
        return
    violations = scan_all_tests()
    if not violations:
        return
    lines = [format_violation(v) for v in violations]
    raise pytest.UsageError(
        "Collection aborted: LLM routing bypasses forbidden with CHAT_LLM_MODE=live.\n"
        + "\n".join(lines)
    )


@pytest.fixture(autouse=True)
def _guard_live_llm_monkeypatch(monkeypatch, request):
    try:
        from app.config import settings
    except Exception:  # noqa: BLE001
        yield
        return
    if not scan_should_enforce(
        chat_llm_mode=settings.CHAT_LLM_MODE,
        decision_scorer_mode=settings.DECISION_SCORER_MODE,
    ):
        yield
        return

    original_setattr = monkeypatch.setattr

    def guarded_setattr(target, name, value=..., raising=True):
        # Only inspect explicit attribute names (not monkeypatch.setattr("dotted.path", value)).
        attr_name: str | None = None
        if isinstance(name, str):
            attr_name = name
        elif value is ... and not isinstance(target, str):
            attr_name = getattr(name, "__name__", None)

        if attr_name in ROUTING_ATTR_DENY and not (
            attr_name == "resolve_turn_route" and "test_turn_dispatch_policy" in request.node.nodeid
        ):
            pytest.fail(
                f"Runtime guard: monkeypatch.setattr on `{attr_name}` forbidden when "
                f"CHAT_LLM_MODE=live (test: {request.node.nodeid})"
            )
        if attr_name in WORKER_PATCH_DENY:
            nodeid = request.node.nodeid
            if "job_chain_scheduler" not in nodeid:
                pytest.fail(
                    f"Runtime guard: monkeypatch.setattr on worker `{attr_name}` forbidden on "
                    f"agent tests when CHAT_LLM_MODE=live (test: {nodeid})"
                )
        if value is ...:
            return original_setattr(target, name)
        if raising is not True:
            return original_setattr(target, name, value, raising=raising)
        return original_setattr(target, name, value)

    monkeypatch.setattr(monkeypatch, "setattr", guarded_setattr)

    import app.llm.chains as chains_mod

    original_override = chains_mod.set_chains_override

    def guarded_chains_override(chains):
        if chains is not None:
            pytest.fail(
                "Runtime guard: set_chains_override(non-None) forbidden when CHAT_LLM_MODE=live "
                f"(test: {request.node.nodeid})"
            )
        return original_override(chains)

    monkeypatch.setattr(chains_mod, "set_chains_override", guarded_chains_override)

    yield
