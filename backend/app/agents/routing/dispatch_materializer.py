"""Mechanical expansion of Supervisor dispatch_tasks (no utterance pattern matching)."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

from app.agents.routing.source_reference import _references_in, resolve_source_reference
from app.llm.schemas import DispatchTask, WorkerRoute

CLARIFICATION_CODES = {
    "multi_source_plan_required": (
        "Multiple sources or jobs need an explicit per-item plan "
        "(dispatch_tasks or one action per source)."
    ),
    "job_action_missing": (
        "Each job control action needs job_action: pause, resume, cancel, or delete."
    ),
    "job_id_unknown": "That job_id is not among open jobs for this thread.",
    "source_field_unreadable": (
        "The selected source field does not contain a readable link or arXiv ID."
    ),
    "job_not_in_queue": "That job could not be found among open jobs for this thread.",
    "dispatch_tasks_empty": "No actions were listed in dispatch_tasks.",
    "supervisor_source_error": "Supervisor reported a source resolution problem.",
    "task_validation_error": "A dispatch task failed validation.",
    "link_resolution": "Link placement needs a clear ROOT and destination node.",
    "chain_plan_incomplete": (
        "Chained work in dispatch_tasks must set defer, after_job_ids, or after_affinity_keys "
        "on each successor task."
    ),
    "supervisor_invoke_failed": "Routing could not be planned for this turn. Please try again.",
    "supervisor_plan_incomplete": (
        "The routing plan looked incomplete for this turn. Please try again or split the request."
    ),
}


@dataclass(frozen=True)
class ClarificationDetail:
    """Structured clarification emitted when Supervisor plan validation fails."""

    code: str
    detail: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class MultiDispatchResult:
    """Outcome of expanding a Supervisor decision into zero or more ``WorkerRoute`` rows."""

    decisions: list[WorkerRoute]
    clarification: ClarificationDetail | None = None

    @property
    def clarification_code(self) -> str | None:
        """Clarification code when ``clarification`` is set, else None."""
        return self.clarification.code if self.clarification else None


def clarification_message(code: str, *, extra: str = "") -> str:
    """Map a materializer clarification code to user-visible text.

    Args:
        code: Key in ``CLARIFICATION_CODES``.
        extra: Optional override for supervisor or validation errors.

    Returns:
        Human-readable clarification string.
    """
    base = CLARIFICATION_CODES.get(code, CLARIFICATION_CODES["task_validation_error"])
    if extra and code == "supervisor_source_error":
        return extra
    if extra and code == "task_validation_error":
        return extra
    return base


def _field_sort_key(name: str) -> tuple[int, str]:
    """Sort custom field names by embedded numeric suffix, then lexicographically.

    Args:
        name: Custom field key from the dock.

    Returns:
        Tuple suitable for ``sorted(..., key=...)``.
    """
    match = re.search(r"(\d+)", name)
    return (int(match.group(1)) if match else 999, name)


def ordered_field_references(fields: dict[str, Any]) -> list[tuple[str, str]]:
    """List ``(field_name, first_url_or_arxiv_ref)`` pairs in stable field order.

    Args:
        fields: Dock custom fields (skips ``raw_text`` and empty values).

    Returns:
        Ordered pairs of fields that contain at least one source reference.
    """
    rows: list[tuple[str, str]] = []
    for name, value in sorted((fields or {}).items(), key=lambda item: _field_sort_key(item[0])):
        if name == "raw_text" or value is None:
            continue
        refs = sorted(_references_in(str(value)))
        if refs:
            rows.append((name, refs[0]))
    return rows


def _known_job_ids(session_jobs: dict[str, Any] | None) -> set[str]:
    """Collect job ids from session briefing active and recent job buckets.

    Args:
        session_jobs: ``session_state`` or compatible dict with job lists.

    Returns:
        Set of string job ids visible to validation.
    """
    ids: set[str] = set()
    for bucket in ("active_jobs", "recent_jobs"):
        for job in (session_jobs or {}).get(bucket) or []:
            job_id = job.get("job_id")
            if job_id:
                ids.add(str(job_id))
    return ids


def _task_to_route(task: DispatchTask) -> WorkerRoute:
    """Convert one Supervisor ``DispatchTask`` into a ``WorkerRoute``.

    Args:
        task: Single entry from ``WorkerRoute.dispatch_tasks``.

    Returns:
        Equivalent ``WorkerRoute`` for downstream dispatch and validation.
    """
    return WorkerRoute(
        worker=task.worker,
        intent=task.intent,
        dispatch=task.dispatch,
        reply=task.reply,
        source_field=task.source_field,
        source_reference=task.source_reference,
        source_error=task.source_error,
        title=task.title,
        content=task.content,
        target_id=task.target_id,
        job_action=task.job_action,
        root_id=task.root_id,
        target_ids=task.target_ids,
        defer=task.defer,
        after_job_ids=task.after_job_ids,
        after_affinity_keys=task.after_affinity_keys,
    )


_CHAIN_SPECIALISTS = frozenset({"gist", "intradoc", "link", "reorg", "retrieval"})


def _parallel_dispatch_pair(prev: DispatchTask, curr: DispatchTask) -> bool:
    """Return True when adjacent tasks are independent parallel source dispatches.

    Args:
        prev: Earlier task in ``dispatch_tasks``.
        curr: Following task in the same list.

    Returns:
        True when both specify different ``source_field`` values (no chain blockers).
    """
    return bool(prev.source_field and curr.source_field and prev.source_field != curr.source_field)


def _validate_dispatch_tasks_chain(tasks: list[DispatchTask]) -> ClarificationDetail | None:
    """Require explicit defer or ``after_*`` fields on chained specialist tasks.

    Args:
        tasks: Ordered ``dispatch_tasks`` from the Supervisor.

    Returns:
        ``chain_plan_incomplete`` clarification when ordering is ambiguous, else None.
    """
    for index in range(1, len(tasks)):
        prev, curr = tasks[index - 1], tasks[index]
        if prev.worker not in _CHAIN_SPECIALISTS or curr.worker not in _CHAIN_SPECIALISTS:
            continue
        if not curr.dispatch:
            continue
        if _parallel_dispatch_pair(prev, curr):
            continue
        if curr.defer and not curr.after_job_ids and not curr.after_affinity_keys:
            return ClarificationDetail(code="chain_plan_incomplete")
        if curr.defer or curr.after_job_ids or curr.after_affinity_keys:
            continue
        return ClarificationDetail(code="chain_plan_incomplete")
    return None


def _validate_task(
    route: WorkerRoute,
    *,
    effective_text: str,
    custom_fields: dict[str, Any],
    session_jobs: dict[str, Any] | None,
) -> ClarificationDetail | None:
    """Validate one materialized route before enqueue (jobs, sources, links).

    Args:
        route: Candidate ``WorkerRoute`` from a dispatch task or fan-out.
        effective_text: User utterance after custom-field injection.
        custom_fields: Dock custom fields for source resolution.
        session_jobs: Session job snapshot for id validation.

    Returns:
        ``ClarificationDetail`` when invalid, else None.
    """
    if route.worker == "job_control" or route.intent == "job_control":
        if route.job_action not in {"pause", "resume", "cancel", "delete", "run"}:
            return ClarificationDetail(code="job_action_missing")
        job_id = str(route.target_id or "")
        if not job_id or job_id not in _known_job_ids(session_jobs):
            return ClarificationDetail(
                code="job_id_unknown",
                detail={"job_id": job_id or None},
            )
        return None

    if route.intent in {"source_summary", "source_analysis"}:
        source = resolve_source_reference(
            effective_text,
            custom_fields,
            selected_reference=route.source_reference,
            selected_field=route.source_field,
        )
        if source.error:
            return ClarificationDetail(
                code="supervisor_source_error",
                detail={"message": source.error},
            )
        if not source.url and not str((custom_fields or {}).get("raw_text") or "").strip():
            return ClarificationDetail(
                code="source_field_unreadable",
                detail={"source_field": route.source_field},
            )
        return None

    if route.intent == "status" and route.target_id:
        job_id = str(route.target_id)
        if job_id not in _known_job_ids(session_jobs):
            return ClarificationDetail(
                code="job_not_in_queue",
                detail={"job_id": job_id},
            )

    if (
        route.worker == "link"
        and route.intent == "link"
        and route.dispatch
        and not route.target_ids
        and not route.target_id
    ):
        return ClarificationDetail(
            code="link_resolution",
            detail={"message": "Supervisor plan missing link target_ids."},
        )
    return None


def _apply_source_resolution(
    route: WorkerRoute,
    *,
    effective_text: str,
    custom_fields: dict[str, Any],
) -> WorkerRoute:
    """Fill ``source_reference`` / ``source_field`` from utterance and custom fields.

    Args:
        route: Route for a source worker intent.
        effective_text: User text used to resolve URLs and arXiv ids.
        custom_fields: Dock fields passed to ``resolve_source_reference``.

    Returns:
        Original route or a copy with resolved source fields when a URL is found.
    """
    if route.intent not in {"source_summary", "source_analysis"}:
        return route
    source = resolve_source_reference(
        effective_text,
        custom_fields,
        selected_reference=route.source_reference,
        selected_field=route.source_field,
    )
    if source.url:
        updates: dict[str, Any] = {"source_reference": source.url}
        if source.field_name:
            updates["source_field"] = source.field_name
        return route.model_copy(update=updates)
    return route


def _multi_source_gate_violation(decision: WorkerRoute, fields: dict[str, Any]) -> bool:
    """True when multiple URL fields require ``dispatch_tasks`` or fan-out plan.

    Args:
        decision: Top-level Supervisor decision before expansion.
        fields: Custom fields containing two or more source references.

    Returns:
        True if the decision is an underspecified multi-source dispatch.
    """
    url_fields = ordered_field_references(fields)
    if len(url_fields) < 2:
        return False
    if decision.dispatch_tasks or decision.fan_out_same_worker:
        return False
    if (
        decision.worker == "conversation"
        and not decision.dispatch
        and decision.reply
        and not decision.dispatch_tasks
    ):
        return True
    if not decision.multi_action:
        return False
    if not decision.dispatch:
        return False
    if decision.worker not in {"gist", "intradoc", "link", "reorg", "retrieval"}:
        return False
    return bool(decision.source_field or decision.source_reference)


def materialize_dispatches(
    decision: WorkerRoute,
    *,
    effective_text: str,
    custom_fields: dict[str, Any] | None,
    session_jobs: dict[str, Any] | None,
    dispatch_allowed: bool,
    project_id: str = "",
    introduction: str = "",
    routing_context: dict[str, Any] | None = None,
) -> MultiDispatchResult:
    """Validate Supervisor output and emit one ``WorkerRoute`` per action.

    Handles ``dispatch_tasks``, gist/intradoc fan-out across URL fields, multi-source
    gates, source errors, and per-task chain validation.

    Args:
        decision: Raw Supervisor ``WorkerRoute``.
        effective_text: Utterance after custom-field preprocessing.
        custom_fields: Dock custom fields for references and fan-out.
        session_jobs: Job lists for control/status validation.
        dispatch_allowed: Whether foreground dock dispatch is permitted.
        project_id: Project id (reserved for future validation hooks).
        introduction: Project scope text (reserved for future validation hooks).

    Returns:
        ``MultiDispatchResult`` with routes and optional ``clarification``.
    """
    from app.agents.routing.supervisor_prep import apply_intradoc_staging_protocol

    fields = custom_fields or {}
    staging_context = routing_context or {"custom_fields": fields}
    decision = apply_intradoc_staging_protocol(decision, staging_context)

    if decision.source_error and decision.source_error in CLARIFICATION_CODES:
        return MultiDispatchResult(
            decisions=[],
            clarification=ClarificationDetail(
                code=str(decision.source_error),
                detail={"message": str(decision.content or "")} if decision.content else {},
            ),
        )

    if decision.dispatch_tasks:
        chain_err = _validate_dispatch_tasks_chain(list(decision.dispatch_tasks))
        if chain_err:
            return MultiDispatchResult(decisions=[], clarification=chain_err)
        routes: list[WorkerRoute] = []
        for task in decision.dispatch_tasks:
            route = _task_to_route(task)
            error = _validate_task(
                route,
                effective_text=effective_text,
                custom_fields=fields,
                session_jobs=session_jobs,
            )
            if error:
                return MultiDispatchResult(decisions=[], clarification=error)
            route = _apply_source_resolution(
                route,
                effective_text=effective_text,
                custom_fields=fields,
            )
            routes.append(route)
        if not routes:
            return MultiDispatchResult(
                decisions=[],
                clarification=ClarificationDetail(code="dispatch_tasks_empty"),
            )
        return MultiDispatchResult(decisions=routes)

    if decision.fan_out_same_worker and dispatch_allowed and decision.dispatch:
        if decision.worker not in {"gist", "intradoc"}:
            return MultiDispatchResult(decisions=[decision])
        if decision.intent not in {"source_summary", "source_analysis"}:
            return MultiDispatchResult(decisions=[decision])
        field_refs = ordered_field_references(fields)
        if len(field_refs) <= 1:
            return MultiDispatchResult(decisions=[decision])
        clones: list[WorkerRoute] = []
        for field_name, ref in field_refs:
            cloned = decision.model_copy(deep=True)
            cloned.source_field = field_name
            cloned.source_reference = ref
            clones.append(cloned)
        return MultiDispatchResult(decisions=clones)

    if _multi_source_gate_violation(decision, fields):
        return MultiDispatchResult(
            decisions=[],
            clarification=ClarificationDetail(code="multi_source_plan_required"),
        )

    if decision.source_error:
        return MultiDispatchResult(
            decisions=[],
            clarification=ClarificationDetail(
                code="supervisor_source_error",
                detail={"message": str(decision.source_error)},
            ),
        )

    single = _apply_source_resolution(
        decision,
        effective_text=effective_text,
        custom_fields=fields,
    )
    return MultiDispatchResult(decisions=[single])
