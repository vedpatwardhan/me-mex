"""Turn-end metadata derived from materialized Supervisor plan (no ``tasks[0]`` heuristic)."""

from __future__ import annotations

from typing import Any


def specialist_workers_materialized(turn_state: dict[str, Any]) -> list[str]:
    """Distinct specialist workers with ``dispatch=true`` on the materialized plan."""
    seen: set[str] = set()
    out: list[str] = []
    for row in turn_state.get("materialized_decisions") or []:
        if not isinstance(row, dict):
            continue
        worker = str(row.get("worker") or "")
        if not worker or worker in {"conversation"}:
            continue
        if row.get("dispatch") is False:
            continue
        if worker in seen:
            continue
        seen.add(worker)
        out.append(worker)
    return out


def turn_end_route_label(turn_state: dict[str, Any]) -> str:
    """``details.route`` for ``turn_end`` SSE (all dispatched specialists, not first task only)."""
    clarify = turn_state.get("clarify")
    if clarify:
        return str(clarify.get("route") or clarify.get("error_code") or "clarify")
    specialists = specialist_workers_materialized(turn_state)
    if specialists:
        return ",".join(specialists)
    return "conversation"


def final_work_queue_worker(turn_state: dict[str, Any]) -> str | None:
    """Last non-conversation worker on ``work_queue`` (plan order), for ``turn_end`` metadata."""
    last: str | None = None
    for row in turn_state.get("work_queue") or []:
        if not isinstance(row, dict):
            continue
        decision = row.get("decision") or {}
        worker = str(row.get("worker_kind") or decision.get("worker") or "")
        if worker and worker != "conversation":
            last = worker
    return last
