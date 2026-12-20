"""Minimal Supervisor user message (binding + state only)."""

from __future__ import annotations

from typing import Any

from app.config import settings


def supervisor_human_payload(
    text: str,
    routing_context: dict[str, Any],
    routing_binding: dict[str, Any],
) -> dict[str, Any]:
    """Build the minimal JSON user message for the Supervisor routing LLM call.

    Includes utterance text, slim graph/session/memory slices, and binding hints
    without duplicating full briefing payloads.

    Args:
        text: Effective user utterance for this turn.
        routing_context: Dock routing context after preprocessing.
        routing_binding: Output of ``routing_binding_hints`` for this context.

    Returns:
        Dict suitable as the human side of the Supervisor chat payload.
    """
    session = routing_context.get("session_state") or {}
    hints = routing_context.get("routing_hints") or {}

    def _jobs(bucket: str, limit: int = 10) -> list[dict[str, str]]:
        """Extract compact job rows from a session_state bucket.

        Args:
            bucket: Key on ``session_state`` (e.g. ``active_jobs``).
            limit: Maximum rows to include.

        Returns:
            List of dicts with job_id, worker, and status strings.
        """
        rows: list[dict[str, str]] = []
        for job in (session.get(bucket) or [])[:limit]:
            job_id = job.get("job_id")
            if not job_id:
                continue
            rows.append(
                {
                    "job_id": str(job_id),
                    "worker": str(job.get("worker") or ""),
                    "status": str(job.get("status") or ""),
                }
            )
        return rows

    graph = routing_context.get("graph_candidates") or []
    resolved = routing_context.get("resolved_refs") or {}
    resolved_slice = {
        "node_ids": list(resolved.get("node_ids") or [])[:24],
        "by_name": resolved.get("by_name") or {},
        "unresolved_names": list(resolved.get("unresolved_names") or [])[:8],
        "symbols": resolved.get("symbols") or {},
        "ui_selected": list(resolved.get("ui_selected") or []),
    }
    return {
        "text": text,
        "project_scope_status": routing_context.get("project_scope_status"),
        "custom_fields": routing_context.get("custom_fields") or {},
        "pinned_root_id": routing_context.get("pinned_root_id"),
        "resolved_refs": resolved_slice,
        "graph_candidates": graph[: settings.SUPERVISOR_GRAPH_CANDIDATES_PAYLOAD],
        "routing_binding_hints": routing_binding,
        "planning_contract": routing_context.get("planning_contract") or {},
        "session_state": {
            "active_jobs": _jobs("active_jobs"),
            "pending_jobs": _jobs("pending_jobs"),
            "pending_approval_count": session.get("pending_approval_count") or 0,
        },
        "routing_hints": {
            "focus_root": hints.get("focus_root"),
            "current_source": hints.get("current_source"),
            "recent_turns": (hints.get("recent_turns") or [])[-4:],
        },
    }
