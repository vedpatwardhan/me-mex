"""Append-only JSONL log of dock routing turns for SFT/RL dataset export."""

from __future__ import annotations

import hashlib
import json
import logging
import os
import threading
from copy import deepcopy
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from app.agents.routing.routing_payload import slim_routing_context
from app.agents.routing.supervisor_prep import supervisor_human_payload
from app.config import settings
from app.llm.schemas.workers import format_worker_route_intent_guide
from app.prompts import load_prompt
from app.services.llm_tracer import llm_tracer

logger = logging.getLogger("memex.v2.routing_turn_log")
_lock = threading.Lock()
_prompt_bundle_hash: str | None = None

_ROUTE_SUMMARY_KEYS = (
    "worker",
    "intent",
    "dispatch",
    "source_field",
    "source_reference",
    "root_id",
    "target_id",
    "target_ids",
    "node_kind",
)


def supervisor_prompt_bundle_hash() -> str:
    """Stable hash of the Supervisor system prompt template (empty scope baseline)."""
    global _prompt_bundle_hash
    if _prompt_bundle_hash is None:
        guide = format_worker_route_intent_guide()
        rendered = load_prompt("worker_route", project_scope="", intent_guide=guide)
        _prompt_bundle_hash = hashlib.sha256(rendered.encode("utf-8")).hexdigest()[:16]
    return _prompt_bundle_hash


def _redact_custom_fields(fields: dict[str, Any]) -> dict[str, Any]:
    out = deepcopy(fields or {})
    cap = settings.ROUTING_TURN_RAW_TEXT_MAX_CHARS
    raw = out.get("raw_text")
    if raw is not None:
        text = str(raw)
        if cap <= 0:
            out["raw_text"] = None
            out["raw_text_omitted"] = True
        elif len(text) > cap:
            out["raw_text"] = text[:cap]
            out["raw_text_truncated"] = True
    return out


def _route_summaries(materialized: list[dict[str, Any]] | None) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for item in materialized or []:
        if not isinstance(item, dict):
            continue
        if item.get("worker") == "conversation":
            continue
        row = {k: item[k] for k in _ROUTE_SUMMARY_KEYS if item.get(k) is not None}
        if row:
            rows.append(row)
    return rows


def build_routing_turn_record(
    *,
    turn_state: dict[str, Any],
    project_id: str,
    thread_id: str,
    turn_id: str,
    user_text: str,
    turn_kind: str = "dock",
    aborted: bool = False,
    dispatched: bool = False,
    worker_kind: str | None = None,
    job_ids: list[str] | None = None,
    graph_write: bool = False,
    details_route: str | None = None,
    worker_completion: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Pure builder: one routing-turn row (no I/O)."""
    turn_context = turn_state.get("turn_context") or {}
    text = user_text or ""
    max_text = settings.ROUTING_TURN_TEXT_MAX_CHARS
    clarify = turn_state.get("clarify")
    materialize: dict[str, Any]
    if clarify:
        detail = clarify.get("detail") or {}
        materialize = {
            "clarify": {
                "code": clarify.get("error_code") or clarify.get("route"),
                "route": clarify.get("route"),
                "detail": detail if isinstance(detail, dict) else {},
            }
        }
    else:
        materialize = {"routes": _route_summaries(turn_state.get("materialized_decisions"))}

    supervisor_payload = supervisor_human_payload(text, turn_context)
    record: dict[str, Any] = {
        "turn_id": turn_id,
        "thread_id": thread_id,
        "project_id": project_id,
        "turn_kind": turn_kind,
        "timestamp_utc": datetime.now(UTC).isoformat(),
        "prompt_bundle_hash": supervisor_prompt_bundle_hash(),
        "git_sha": os.getenv("GIT_SHA") or os.getenv("ME_MEX_BUILD_ID"),
        "user_text_len": len(text),
        "user_text": text[:max_text] if len(text) > max_text else text,
        "user_text_truncated": len(text) > max_text,
        "custom_fields": _redact_custom_fields(turn_context.get("custom_fields") or {}),
        "project_scope_status": turn_context.get("project_scope_status"),
        "supervisor_human_payload": supervisor_payload,
        "routing_context_slim": slim_routing_context(turn_context),
        "planning_contract": turn_context.get("planning_contract") or {},
        "supervisor_decision": turn_state.get("supervisor_decision"),
        "scope_blocked": turn_state.get("scope_blocked"),
        "materialize": materialize,
        "turn_outcome": turn_state.get("turn_outcome"),
        "dispatched": dispatched,
        "worker_kind": worker_kind,
        "job_ids": list(job_ids or []),
        "graph_write": graph_write,
        "details_route": details_route,
        "aborted": aborted,
        "llm_trace_session_id": llm_tracer.get_session_id(),
    }
    if worker_completion:
        record["worker_completion"] = worker_completion
    return record


def append_routing_turn(record: dict[str, Any]) -> Path | None:
    """Append one JSON line; never raises."""
    if not settings.ROUTING_TURN_LOG_ENABLED:
        return None
    try:
        day = datetime.now(UTC).strftime("%Y-%m-%d")
        out_dir = Path(settings.ROUTING_TURN_LOG_DIR)
        out_dir.mkdir(parents=True, exist_ok=True)
        path = out_dir / f"{day}.jsonl"
        line = json.dumps(record, ensure_ascii=False, default=str) + "\n"
        with _lock, path.open("a", encoding="utf-8") as handle:
            handle.write(line)
        return path
    except OSError as exc:
        logger.warning("routing_turn_log_failed: %s", exc)
        return None


def log_routing_turn(**kwargs: Any) -> None:
    """Build and append one routing-turn row (fail-safe)."""
    try:
        append_routing_turn(build_routing_turn_record(**kwargs))
    except Exception:
        logger.warning("routing_turn_record_failed", exc_info=True)
