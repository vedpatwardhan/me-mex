"""DAG pending jobs: materialize context from predecessors and unblock rules."""

from __future__ import annotations

from typing import Any

_SUCCESS_PREDECESSOR_STATUSES = frozenset({"done"})
_FAILED_PREDECESSOR_STATUSES = frozenset({"error", "cancelled", "dismissed"})


def predecessor_unblocks_successors(job: dict[str, Any]) -> bool:
    """True when a finished predecessor may unblock chained pending jobs."""
    return str(job.get("status") or "") in _SUCCESS_PREDECESSOR_STATUSES


def predecessor_failed(job: dict[str, Any]) -> bool:
    return str(job.get("status") or "") in _FAILED_PREDECESSOR_STATUSES


def all_predecessors_satisfied(
    blocked_by: list[str],
    job_by_id: dict[str, dict[str, Any]],
) -> tuple[bool, str]:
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


def _root_id_from_source_worker_output(output: dict[str, Any]) -> str | None:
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
        and not (merged_fields.get("root_id") or decision.get("root_id"))
        and predecessors
        and str(predecessors[0].get("worker") or "") in _SOURCE_WORKERS
    ):
        return None, "Could not resolve ROOT from source-worker predecessor for link job."
    return materialized, ""
