"""DAG pending jobs: materialize context from predecessors and unblock rules."""

from __future__ import annotations

from typing import Any

_SUCCESS_PREDECESSOR_STATUSES = frozenset({"done"})
_FAILED_PREDECESSOR_STATUSES = frozenset({"error", "cancelled", "dismissed"})


def predecessor_unblocks_successors(job: dict[str, Any]) -> bool:
    """True when a finished predecessor may unblock chained pending jobs."""
    return str(job.get("status") or "") in _SUCCESS_PREDECESSOR_STATUSES


def predecessor_failed(job: dict[str, Any]) -> bool:
    """Return True when a predecessor finished in a state that blocks chained successors."""
    return str(job.get("status") or "") in _FAILED_PREDECESSOR_STATUSES


def all_predecessors_satisfied(
    blocked_by: list[str],
    job_by_id: dict[str, dict[str, Any]],
) -> tuple[bool, str]:
    """Check whether every listed predecessor job exists and completed successfully.

    Returns:
        Tuple of (satisfied, human-readable reason when not satisfied).
    """
    if not blocked_by:
        return True, ""
    for pid in blocked_by:
        pred = job_by_id.get(pid)
        if not pred:
            return False, f"missing predecessor {pid}"
        if predecessor_failed(pred):
            return False, f"predecessor {pid} failed"
        if not predecessor_unblocks_successors(pred):
            return False, f"predecessor {pid} not done"
    return True, ""


def would_create_cycle(
    *,
    new_job_id: str,
    blocked_by_job_ids: list[str],
    jobs: dict[str, dict[str, Any]],
) -> bool:
    """DFS: new edge pending->... if any blocker transitively depends on new_job_id."""
    if not blocked_by_job_ids:
        return False

    def depends_on(job_id: str, target: str, visiting: set[str]) -> bool:
        """DFS helper: True if ``job_id`` transitively depends on ``target``."""
        if job_id == target:
            return True
        if job_id in visiting:
            return False
        visiting.add(job_id)
        job = jobs.get(job_id)
        if not job:
            return False
        for pid in job.get("blocked_by_job_ids") or []:
            if depends_on(str(pid), target, visiting):
                return True
        return False

    for pid in blocked_by_job_ids:
        if depends_on(str(pid), new_job_id, set()):
            return True
    return False


_SOURCE_WORKERS = frozenset({"gist", "intradoc"})


def _pending_route_source_url(
    merged_fields: dict[str, Any],
    decision: dict[str, Any],
) -> str:
    """Resolve the URL implied by a pending link job's fields and supervisor decision."""
    from app.agents.routing.source_reference import resolve_source_reference

    resolved = resolve_source_reference(
        "",
        merged_fields,
        selected_reference=decision.get("source_reference"),
        selected_field=decision.get("source_field"),
    )
    return str(resolved.url or "")


def _pick_source_predecessor(
    predecessors: list[dict[str, Any]],
    *,
    pending_url: str,
) -> dict[str, Any] | None:
    """Choose the gist/intradoc predecessor whose output best matches ``pending_url``."""
    if not predecessors:
        return None
    if pending_url:
        matched = [
            p
            for p in predecessors
            if str((p.get("output") or {}).get("source_url") or "") == pending_url
        ]
        if matched:
            for p in reversed(matched):
                if str(p.get("worker") or "") == "intradoc":
                    return p
            return matched[-1]
    for p in reversed(predecessors):
        if str(p.get("worker") or "") == "intradoc":
            return p
    return predecessors[-1]


def _root_id_from_source_worker_output(output: dict[str, Any]) -> str | None:
    """Extract committed ROOT id from nested gist/intradoc worker output shapes."""
    result = output.get("result")
    if isinstance(result, dict):
        if result.get("root_id"):
            return str(result["root_id"])
        nested = result.get("result")
        if isinstance(nested, dict) and nested.get("root_id"):
            return str(nested["root_id"])
    if output.get("root_id"):
        return str(output["root_id"])
    return None


def materialize_successor_context(
    pending_job: dict[str, Any],
    predecessors: list[dict[str, Any]],
) -> tuple[dict[str, Any] | None, str]:
    """
    Merge predecessor outputs into dispatch_context for starting a pending job.
    Returns (merged_context, error_message).
    """
    base = dict(pending_job.get("dispatch_context") or {})
    merged_fields = dict(base.get("custom_fields") or {})
    decision = dict(base.get("supervisor_decision") or {})

    worker = str(pending_job.get("worker") or pending_job.get("kind") or "")
    source_preds = [
        p for p in predecessors if str(p.get("worker") or p.get("kind") or "") in _SOURCE_WORKERS
    ]
    if worker == "link" and source_preds:
        pending_url = _pending_route_source_url(merged_fields, decision)
        chosen = _pick_source_predecessor(source_preds, pending_url=pending_url)
        if chosen:
            output = chosen.get("output") or {}
            rid = _root_id_from_source_worker_output(output)
            if rid:
                merged_fields["root_id"] = rid
                decision["root_id"] = rid
            if output.get("source_url"):
                merged_fields["url"] = str(output["source_url"])
    else:
        for pred in predecessors:
            output = pred.get("output") or {}
            pred_worker = str(pred.get("worker") or pred.get("kind") or "")
            if pred_worker in _SOURCE_WORKERS:
                rid = _root_id_from_source_worker_output(output)
                if rid:
                    merged_fields.setdefault("root_id", rid)
                    decision.setdefault("root_id", rid)
            if output.get("source_url"):
                merged_fields.setdefault("url", str(output["source_url"]))
            if worker == "reorg" and pred_worker == "link":
                link_root = output.get("root_id") or decision.get("root_id")
                if link_root:
                    merged_fields.setdefault("root_id", str(link_root))
                    decision.setdefault("root_id", str(link_root))

    base["custom_fields"] = merged_fields
    base["supervisor_decision"] = decision
    materialized = dict(base)
    materialized["materialized_from_predecessors"] = [
        str(p.get("job_id")) for p in predecessors if p.get("job_id")
    ]

    if (
        worker == "link"
        and source_preds
        and not (merged_fields.get("root_id") or decision.get("root_id"))
    ):
        return None, "Could not resolve ROOT from source-worker predecessor for link job."
    return materialized, ""
