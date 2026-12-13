"""Minimal Supervisor user message (binding + state only)."""

from __future__ import annotations

from typing import Any


def supervisor_human_payload(
    text: str,
    routing_context: dict[str, Any],
    routing_binding: dict[str, Any],
) -> dict[str, Any]:
    session = routing_context.get("session_state") or {}
    memory = routing_context.get("routing_memory") or {}

    def _jobs(bucket: str, limit: int = 10) -> list[dict[str, str]]:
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
    return {
        "text": text,
        "project_scope_status": routing_context.get("project_scope_status"),
        "custom_fields": routing_context.get("custom_fields") or {},
        "pinned_root_id": routing_context.get("pinned_root_id"),
        "graph_candidates": graph[:12],
        "routing_binding_hints": routing_binding,
        "planning_contract": routing_context.get("planning_contract") or {},
        "session_state": {
            "active_jobs": _jobs("active_jobs"),
            "pending_jobs": _jobs("pending_jobs"),
            "pending_approval_count": session.get("pending_approval_count") or 0,
        },
        "routing_memory": {
            "focus_root": memory.get("focus_root"),
            "current_source": memory.get("current_source"),
            "recent_turns": (memory.get("recent_turns") or [])[-4:],
        },
    }
