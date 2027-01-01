"""Append-only JSONL log of dock routing turns for SFT/RL dataset export."""

from __future__ import annotations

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
from app.services.llm_tracer import llm_provenance, llm_tracer
from app.services.prompt_bundle_hashes import supervisor_rendered_prompt_hash

logger = logging.getLogger("memex.v2.routing_turn_log")
_lock = threading.Lock()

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
    return supervisor_rendered_prompt_hash()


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
    custom_fields = _redact_custom_fields(turn_context.get("custom_fields") or {})
    content_refs: list[dict[str, Any]] = []
    if custom_fields.get("raw_text_truncated") and job_ids:
        content_refs.append({"kind": "job_ids", "ids": list(job_ids)})

    record_kind = "completion" if turn_kind == "completion" else "dock"
    record: dict[str, Any] = {
        "record_kind": record_kind,
        "turn_id": turn_id,
        "thread_id": thread_id,
        "project_id": project_id,
        "turn_kind": turn_kind,
        "timestamp_utc": datetime.now(UTC).isoformat(),
        "provenance": llm_provenance(),
        "prompt_bundle_hash": supervisor_prompt_bundle_hash(),
        "git_sha": os.getenv("GIT_SHA") or os.getenv("ME_MEX_BUILD_ID"),
        "user_text_len": len(text),
        "user_text": text[:max_text] if len(text) > max_text else text,
        "user_text_truncated": len(text) > max_text,
        "custom_fields": custom_fields,
        "content_refs": content_refs,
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
        "llm_call_count": llm_tracer.get_session_step_count(),
        "label_hints": {
            "aborted": bool(aborted),
            "clarify": bool(clarify),
            "scope_blocked": bool(turn_state.get("scope_blocked")),
            "dispatched": bool(dispatched),
            "graph_write": bool(graph_write),
        },
    }
    if worker_completion:
        record["worker_completion"] = worker_completion
    return record


def build_job_outcome_record(
    *,
    job: dict[str, Any],
    output: dict[str, Any],
) -> dict[str, Any]:
    """One background job terminal row (no I/O)."""
    status = str(job.get("status") or "")
    return {
        "record_kind": "job",
        "timestamp_utc": datetime.now(UTC).isoformat(),
        "provenance": llm_provenance(),
        "git_sha": os.getenv("GIT_SHA") or os.getenv("ME_MEX_BUILD_ID"),
        "job_id": job.get("job_id"),
        "worker_kind": job.get("worker") or job.get("kind"),
        "parent_turn_id": job.get("parent_turn_id"),
        "thread_id": job.get("thread_id"),
        "project_id": job.get("project_id"),
        "terminal_status": status,
        "graph_write": bool(output.get("graph_write")),
        "error": bool(output.get("error")),
        "approval_id": output.get("approval_id"),
        "llm_trace_session_id": llm_tracer.get_session_id(),
        "llm_call_count": llm_tracer.get_session_step_count(),
    }


def build_turn_revert_record(
    *,
    turn_id: str,
    thread_id: str,
    project_id: str,
    removed_turn_ids: list[str],
) -> dict[str, Any]:
    return {
        "record_kind": "revert",
        "timestamp_utc": datetime.now(UTC).isoformat(),
        "provenance": llm_provenance(),
        "turn_id": turn_id,
        "thread_id": thread_id,
        "project_id": project_id,
        "user_reverted": True,
        "removed_turn_ids": removed_turn_ids,
    }


def _ledger_enabled() -> bool:
    return bool(settings.ROUTING_TURN_LOG_ENABLED)


def append_turn_ledger(record: dict[str, Any]) -> Path | None:
    """Append one JSON line to the turn ledger; never raises."""
    if not _ledger_enabled():
        return None
    try:
        day = datetime.now(UTC).strftime("%Y-%m-%d")
        out_dir = Path(settings.TURN_LEDGER_LOG_DIR)
        out_dir.mkdir(parents=True, exist_ok=True)
        path = out_dir / f"{day}.jsonl"
        line = json.dumps(record, ensure_ascii=False, default=str) + "\n"
        with _lock, path.open("a", encoding="utf-8") as handle:
            handle.write(line)
        return path
    except OSError as exc:
        logger.warning("routing_turn_log_failed: %s", exc)
        return None


def append_routing_turn(record: dict[str, Any]) -> Path | None:
    """Backward-compatible alias for :func:`append_turn_ledger`."""
    return append_turn_ledger(record)


def log_routing_turn(**kwargs: Any) -> None:
    """Build and append one routing-turn row (fail-safe)."""
    try:
        append_turn_ledger(build_routing_turn_record(**kwargs))
    except Exception:
        logger.warning("routing_turn_record_failed", exc_info=True)


def log_job_outcome(*, job: dict[str, Any], output: dict[str, Any]) -> None:
    try:
        append_turn_ledger(build_job_outcome_record(job=job, output=output))
    except Exception:
        logger.warning("job_outcome_record_failed", exc_info=True)


def log_turn_revert(
    *,
    turn_id: str,
    thread_id: str,
    project_id: str,
    removed_turn_ids: list[str],
) -> None:
    try:
        append_turn_ledger(
            build_turn_revert_record(
                turn_id=turn_id,
                thread_id=thread_id,
                project_id=project_id,
                removed_turn_ids=removed_turn_ids,
            )
        )
    except Exception:
        logger.warning("turn_revert_record_failed", exc_info=True)
