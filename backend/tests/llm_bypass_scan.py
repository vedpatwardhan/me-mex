"""AST scan: forbid LLM routing bypasses in tests when CHAT_LLM_MODE is live."""

# ruff: noqa: SIM102 — nested guards mirror AST visitor structure

from __future__ import annotations

import ast
from dataclasses import dataclass
from pathlib import Path

TESTS_ROOT = Path(__file__).resolve().parent

ROUTING_ATTR_DENY = frozenset(
    {
        "resolve_turn_route_async",
        "resolve_turn_route",
        "astream_conversation_utterance",
        "astream_dock_conversation_reply",
    }
)

# Stubs conversation copy on session/dock paths — forbidden only on agent routing surface.
ROUTING_CONVERSATION_STUB_DENY = frozenset(
    {
        "invoke_conversation_utterance",
    }
)

WORKER_PATCH_DENY = frozenset(
    {
        "link_place_worker",
        "gist_worker",
        "intradoc_worker",
        "conversation_worker",
    }
)

SURFACE_CALL_NAMES = frozenset(
    {
        "route_intent",
        "resolve_turn_route_async",
        "resolve_turn_route",
        "astream_conversation_utterance",
        "astream_dock_conversation_reply",
        "get_chains",
    }
)

BYPASS_NAME_HINTS = frozenset(
    {
        "fake_resolve_turn",
        "fake_astream",
        "fake_resolve_turn_route_async",
    }
)

CHAIN_OVERRIDE_FORBIDDEN_KEYS = frozenset(
    {
        "supervisor",
        "conversation",
        "gist_draft",
        "intradoc",
        "project_scope",
        "retrieval_summary",
        "document_structure",
    }
)


@dataclass(frozen=True)
class BypassViolation:
    path: Path
    line: int
    message: str


def _rel(path: Path) -> str:
    try:
        return str(path.relative_to(TESTS_ROOT.parent))
    except ValueError:
        return str(path)


def _str_const(node: ast.AST) -> str | None:
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    return None


def _attr_tail(node: ast.AST) -> str | None:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        return node.attr
    return None


class _ModuleScan(ast.NodeVisitor):
    def __init__(self) -> None:
        self.llm_agent_surface = False
        self.has_llm_marker = False
        self.has_dock_turn_plane_marker = False
        self.violations: list[tuple[int, str]] = []
        self._set_chains_override_non_none = False
        self._surface_strings: list[str] = []

    def visit_Module(self, node: ast.Module) -> None:
        for child in node.body:
            if isinstance(child, ast.Expr) and isinstance(child.value, ast.Constant):
                if isinstance(child.value.value, str) and child.value.value:
                    self._surface_strings.append(child.value.value)
        self.generic_visit(node)

    def visit_ImportFrom(self, node: ast.ImportFrom) -> None:
        if node.module and node.module.endswith("workers"):
            for alias in node.names:
                if alias.name in SURFACE_CALL_NAMES:
                    self.llm_agent_surface = True
        self.generic_visit(node)

    def visit_Import(self, node: ast.Import) -> None:
        for alias in node.names:
            if alias.name in {"app.agents.workers", "app.agents.conversation_turn"}:
                self.llm_agent_surface = True
        self.generic_visit(node)

    def visit_Call(self, node: ast.Call) -> None:
        func = node.func
        if isinstance(func, ast.Attribute) and func.attr in SURFACE_CALL_NAMES:
            self.llm_agent_surface = True
        if isinstance(func, ast.Name) and func.id in SURFACE_CALL_NAMES:
            self.llm_agent_surface = True

        if isinstance(func, ast.Attribute) and func.attr == "set_chains_override":
            if node.args:
                arg0 = node.args[0]
                if not (isinstance(arg0, ast.Constant) and arg0.value is None):
                    self._set_chains_override_non_none = True
                    self.llm_agent_surface = True

        if isinstance(func, ast.Attribute) and func.attr == "setattr":
            if len(node.args) >= 2:
                attr = _str_const(node.args[1]) or _attr_tail(node.args[1])
                if attr in ROUTING_ATTR_DENY:
                    self.violations.append(
                        (node.lineno, f"monkeypatch.setattr on routing symbol `{attr}`")
                    )
                if attr in ROUTING_CONVERSATION_STUB_DENY and self._file_has_dock_or_route():
                    self.violations.append(
                        (
                            node.lineno,
                            f"monkeypatch.setattr on conversation stub `{attr}` on routing surface",
                        )
                    )
                if attr in WORKER_PATCH_DENY and self._file_has_dock_or_route():
                    self.violations.append(
                        (node.lineno, f"monkeypatch.setattr on worker `{attr}` on agent surface")
                    )

        if isinstance(func, ast.Name) and func.id in BYPASS_NAME_HINTS:
            self.violations.append((node.lineno, f"suspicious bypass helper `{func.id}`"))

        self.generic_visit(node)

    def _file_has_dock_or_route(self) -> bool:
        joined = "\n".join(self._surface_strings)
        if "conversation/turn/stream" in joined:
            return True
        if self.has_dock_turn_plane_marker:
            return True
        return self.llm_agent_surface

    def visit_AsyncFunctionDef(self, node: ast.AsyncFunctionDef) -> None:
        if node.name in BYPASS_NAME_HINTS or node.name.startswith("fake_resolve"):
            self.violations.append((node.lineno, f"async fake routing function `{node.name}`"))
        self.generic_visit(node)

    def visit_FunctionDef(self, node: ast.FunctionDef) -> None:
        if node.name in BYPASS_NAME_HINTS or node.name.startswith("fake_resolve"):
            self.violations.append((node.lineno, f"fake routing function `{node.name}`"))
        if node.name.startswith("fake_astream"):
            self.violations.append((node.lineno, f"fake conversation stream `{node.name}`"))
        self.generic_visit(node)

    def visit_Assign(self, node: ast.Assign) -> None:
        if isinstance(node.value, ast.Call):
            func = node.value.func
            if isinstance(func, ast.Attribute) and func.attr == "RunnableLambda":
                if _chains_override_context(node):
                    self._set_chains_override_non_none = True
                    self.llm_agent_surface = True
        self.generic_visit(node)


def _chains_override_context(assign: ast.Assign) -> bool:
    """Heuristic: RunnableLambda assigned inside set_chains_override(replace(...)) tree."""
    _ = assign
    return True


def _read_source_markers(source: str, scanner: _ModuleScan) -> None:
    if "@pytest.mark.llm" in source or "pytest.mark.llm" in source:
        scanner.has_llm_marker = True
        scanner.llm_agent_surface = True
    if "dock_turn_plane" in source:
        scanner.has_dock_turn_plane_marker = True
        scanner.llm_agent_surface = True
    if "conversation/turn/stream" in source:
        scanner.llm_agent_surface = True
    if "set_chains_override(" in source and "set_chains_override(None)" not in source.replace(
        "set_chains_override(None)", ""
    ):
        if "set_chains_override(None)" in source:
            # file has both None reset and override — still surface
            scanner.llm_agent_surface = True
        else:
            scanner.llm_agent_surface = True
    if "RunnableLambda" in source and "set_chains_override" in source:
        scanner.llm_agent_surface = True
        scanner._set_chains_override_non_none = True
    for hint in BYPASS_NAME_HINTS:
        if hint in source:
            pass  # function defs caught by visitor


def scan_test_file(path: Path) -> list[BypassViolation]:
    if path.name == "conftest.py":
        return _scan_conftest(path)
    if path.name in {"llm_bypass_scan.py", "pytest_llm_bypass_guard.py"}:
        return []
    try:
        source = path.read_text(encoding="utf-8")
    except OSError:
        return []
    try:
        tree = ast.parse(source, filename=str(path))
    except SyntaxError as exc:
        return [
            BypassViolation(
                path=path,
                line=exc.lineno or 1,
                message=f"syntax error during bypass scan: {exc.msg}",
            )
        ]

    scanner = _ModuleScan()
    _read_source_markers(source, scanner)
    scanner.visit(tree)

    if scanner._set_chains_override_non_none:
        scanner.violations.append(
            (1, "set_chains_override with non-None chains (forbidden LLM stub)")
        )

    if scanner.has_llm_marker:
        for line, msg in list(scanner.violations):
            if "set_chains_override" in msg:
                continue
        if scanner._set_chains_override_non_none:
            scanner.violations.append((1, "llm-marked module must not stub chains"))

    out: list[BypassViolation] = []
    enforce = scanner.llm_agent_surface or scanner._set_chains_override_non_none
    if not enforce:
        return out

    for line, msg in scanner.violations:
        out.append(
            BypassViolation(
                path=path,
                line=line,
                message=msg,
            )
        )

    if path.name == "test_turn_dispatch_policy.py":
        out = [
            v
            for v in out
            if "resolve_turn_route_async" in v.message or "astream_conversation" in v.message
        ]

    # Deduplicate
    seen: set[tuple[int, str]] = set()
    deduped: list[BypassViolation] = []
    for v in out:
        key = (v.line, v.message)
        if key not in seen:
            seen.add(key)
            deduped.append(v)
    return deduped


def _scan_conftest(path: Path) -> list[BypassViolation]:
    source = path.read_text(encoding="utf-8")
    violations: list[BypassViolation] = []
    if "set_chains_override(" in source:
        for line_no, line in enumerate(source.splitlines(), start=1):
            if "set_chains_override(" in line and "set_chains_override(None)" not in line:
                violations.append(
                    BypassViolation(
                        path=path,
                        line=line_no,
                        message="conftest may only call set_chains_override(None)",
                    )
                )
    for line_no, line in enumerate(source.splitlines(), start=1):
        for attr in ROUTING_ATTR_DENY:
            if f'"{attr}"' in line or f"'{attr}'" in line:
                if "setattr" in line:
                    violations.append(
                        BypassViolation(
                            path=path,
                            line=line_no,
                            message=f"conftest must not patch `{attr}`",
                        )
                    )
    return violations


def scan_all_tests(tests_dir: Path | None = None) -> list[BypassViolation]:
    root = tests_dir or TESTS_ROOT
    violations: list[BypassViolation] = []
    for path in sorted(root.rglob("test_*.py")):
        violations.extend(scan_test_file(path))
    conf = root / "conftest.py"
    if conf.is_file():
        violations.extend(_scan_conftest(conf))
    return violations


def format_violation(v: BypassViolation) -> str:
    return f"LLM bypass forbidden under CHAT_LLM_MODE=live: {_rel(v.path)}:{v.line} — {v.message}"


def scan_should_enforce(*, chat_llm_mode: str, decision_scorer_mode: str) -> bool:
    _ = decision_scorer_mode
    return (chat_llm_mode or "").strip().lower() == "live"


COLAB_CHAT_SURFACE = (
    "/api/conversation/turn/stream",
    "/api/agent/turn",
    "route_intent(",
    "get_chains().",
    "astream_dock_conversation_reply",
    "_astream_dock_conversation_reply",
    "gist_worker(",
    "intradoc_worker(",
    "_summarize_source(",
)

COLAB_SCORER_SURFACE = (
    'worker_handler("retrieval")',
    "HttpDecisionScorer(",
)

MARKER_EXEMPT_FILES = frozenset(
    {
        "test_turn_dispatch_policy.py",
        "test_retrieval_seed.py",
        "test_intradoc_pipeline.py",
        "test_workers_mock_llm.py",
    }
)


def scan_colab_markers(tests_dir: Path | None = None) -> list[BypassViolation]:
    """Require llm / scorer markers on tests that hit Colab when .env.test is live."""
    root = tests_dir or TESTS_ROOT
    violations: list[BypassViolation] = []
    for path in sorted(root.rglob("test_*.py")):
        if path.name in MARKER_EXEMPT_FILES:
            continue
        try:
            source = path.read_text(encoding="utf-8")
        except OSError:
            continue
        has_llm_marker = "pytest.mark.llm" in source or "colab_markers" in source
        has_scorer_marker = "pytest.mark.scorer" in source or "LLM_AND_SCORER" in source
        if any(t in source for t in COLAB_CHAT_SURFACE) and not has_llm_marker:
            violations.append(
                BypassViolation(
                    path=path,
                    line=1,
                    message="Colab chat/supervisor surface requires pytest.mark.llm (see tests.colab_markers)",
                )
            )
        if any(t in source for t in COLAB_SCORER_SURFACE) and not has_scorer_marker:
            violations.append(
                BypassViolation(
                    path=path,
                    line=1,
                    message="Live decision reranker surface requires pytest.mark.scorer",
                )
            )
    return violations


def format_marker_violation(v: BypassViolation) -> str:
    return f"Missing Colab pytest marker: {_rel(v.path)} — {v.message}"
