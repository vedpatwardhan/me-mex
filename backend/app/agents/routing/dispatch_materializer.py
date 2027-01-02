"""Mechanical expansion of Supervisor ``tasks`` (no utterance pattern matching)."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

from app.agents.routing.source_reference import _references_in, resolve_source_reference
from app.llm.schemas import (
    INGEST_SOURCE_INTENTS,
    JOB_CONTROL_MUTATE_INTENTS,
    PROJECT_SCOPE_DISPATCH_INTENTS,
    RouteTask,
    SupervisorPlan,
    WorkerRoute,
)

CLARIFICATION_CODES = {
    "multi_source_plan_required": (
        "Multiple sources or jobs need an explicit per-item plan (one task per source)."
    ),
    "job_control_intent_invalid": (
        "Job control must use a specific intent (pause_job, resume_job, cancel_job, "
        "delete_job, run_job, or job_status)."
    ),
    "job_id_unknown": "That job_id is not among open jobs for this thread.",
    "source_field_unreadable": (
        "The selected source field does not contain a readable link or arXiv ID."
    ),
    "job_not_in_queue": "That job could not be found among open jobs for this thread.",
    "tasks_empty": "No actions were listed in tasks.",
    "supervisor_source_error": "Supervisor reported a source resolution problem.",
    "task_validation_error": "A dispatch task failed validation.",
    "link_resolution": "Link placement needs a clear ROOT and destination node.",
    "chain_plan_incomplete": (
        "Chained work in tasks must set defer, after_job_ids, or after_affinity_keys "
        "on each successor task."
    ),
    "supervisor_invoke_failed": "Routing could not be planned for this turn. Please try again.",
    "supervisor_plan_incomplete": (
        "The routing plan looked incomplete for this turn. Please try again or split the request."
    ),
    "conversation_task_required": (
        "Every plan must include exactly one non-dispatch conversation task with a reply brief."
    ),
    "scope_update_requires_committed": (
        "update_scope requires a committed project introduction; use save_scope for first-time scope."
    ),
    "completion_turn_no_dispatch": (
        "Worker-completion turns may only plan conversation unless the user sent a new message."
    ),
    "gist_root_required": (
        "Select one ROOT gist paper or set root_id for this gist update or delete."
    ),
    "intradoc_target_required": (
        "Select a concept or intradoc ROOT to update, or set target_id on the plan."
    ),
    "intradoc_delete_target_required": (
        "Select a concept, or a ROOT whose concepts should be removed, for delete_intradoc."
    ),
    "link_root_required": ("Select the ROOT paper to link from, or set root_id on create_link."),
    "link_edge_required": (
        "Set target_id to an edge id, or a ROOT plus the other node on delete_link / update_link."
    ),
    "mutable_target_required": "Select the mutable node (NOTE, TODO, or hub) for this action.",
    "reorg_approval_required": "Set target_id to the pending reorg approval_id to apply.",
    "reorg_hub_required": (
        "Each propose_reorg task needs target_id set to one id from reorg_hub_candidates."
    ),
}

# Legacy code keys map to new messages where tests still assert old codes.
CLARIFICATION_CODES["dispatch_tasks_empty"] = CLARIFICATION_CODES["tasks_empty"]


@dataclass(frozen=True)
class ClarificationDetail:
    """Structured clarification emitted when Supervisor plan validation fails."""

    code: str
    detail: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class MultiDispatchResult:
    """Outcome of expanding a Supervisor plan into zero or more ``WorkerRoute`` rows."""

    decisions: list[WorkerRoute]
    clarification: ClarificationDetail | None = None

    @property
    def clarification_code(self) -> str | None:
        """Clarification code when ``clarification`` is set, else None."""
        return self.clarification.code if self.clarification else None


def clarification_message(code: str, *, extra: str = "") -> str:
    """Map a materializer clarification code to user-visible text."""
    base = CLARIFICATION_CODES.get(code, CLARIFICATION_CODES["task_validation_error"])
    if extra and code == "supervisor_source_error":
        return extra
    if extra and code == "task_validation_error":
        return extra
    return base


def build_turn_clarify(clar: ClarificationDetail) -> dict[str, Any]:
    """Canonical turn-state ``clarify`` payload for conversation ``CLARIFICATION`` intent."""
    detail = dict(clar.detail)
    if clar.code == "supervisor_source_error" and detail.get("message"):
        detail.setdefault("supervisor_message", detail.pop("message"))
    return {
        "error_code": clar.code,
        "detail": detail,
        "route": clar.code,
    }


def _field_sort_key(name: str) -> tuple[int, str]:
    match = re.search(r"(\d+)", name)
    return (int(match.group(1)) if match else 999, name)


def ordered_field_references(fields: dict[str, Any]) -> list[tuple[str, str]]:
    """List ``(field_name, first_url_or_arxiv_ref)`` pairs in stable field order."""
    rows: list[tuple[str, str]] = []
    for name, value in sorted((fields or {}).items(), key=lambda item: _field_sort_key(item[0])):
        if name == "raw_text" or value is None:
            continue
        refs = sorted(_references_in(str(value)))
        if refs:
            rows.append((name, refs[0]))
    return rows


def _known_job_ids(session_jobs: dict[str, Any] | None) -> set[str]:
    ids: set[str] = set()
    for bucket in ("active_jobs", "recent_jobs"):
        for job in (session_jobs or {}).get(bucket) or []:
            job_id = job.get("job_id")
            if job_id:
                ids.add(str(job_id))
    return ids


_CHAIN_SPECIALISTS = frozenset({"gist", "intradoc", "link", "reorg", "retrieval"})
_INGEST_WORKERS = frozenset({"gist", "intradoc"})


def _parallel_dispatch_pair(prev: RouteTask, curr: RouteTask) -> bool:
    return bool(prev.source_field and curr.source_field and prev.source_field != curr.source_field)


def _validate_tasks_chain(tasks: list[RouteTask]) -> ClarificationDetail | None:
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


def _gist_title_body_commit_ready(
    route: WorkerRoute,
    custom_fields: dict[str, Any] | None,
) -> bool:
    """ROOT gist commit from user-supplied title/body (no URL ingest)."""
    if route.worker != "gist" or route.intent != "create_gist":
        return False
    fields = custom_fields or {}
    title = str(route.title or fields.get("title") or "").strip()
    body = str(route.content or fields.get("gist") or fields.get("content") or "").strip()
    return bool(title and body)


def _gist_mutate_root_resolvable(
    route: WorkerRoute,
    routing_context: dict[str, Any] | None,
    *,
    store: Any | None = None,
    project_id: str | None = None,
) -> bool:
    if route.root_id:
        return True
    if store is not None and project_id and routing_context is not None:
        from app.agents.routing.dispatch_context import dispatch_root_id

        snap = {**routing_context, "supervisor_decision": route.model_dump()}
        return dispatch_root_id(snap, store=store, project_id=project_id) is not None
    selected = (routing_context or {}).get("selected_node_ids") or []
    return len(selected) == 1


def _intradoc_create_allows_ingest_without_url(
    route: WorkerRoute,
    custom_fields: dict[str, Any],
) -> bool:
    if route.worker != "intradoc" or route.intent != "create_intradoc":
        return False
    raw = str((custom_fields or {}).get("raw_text") or "").strip()
    if not raw:
        return False
    if str(route.root_id or "").strip():
        return True
    return bool(raw)


def _intradoc_update_target_resolvable(
    route: WorkerRoute,
    routing_context: dict[str, Any] | None,
) -> bool:
    if route.target_id:
        return True
    selected = (routing_context or {}).get("selected_node_ids") or []
    return len(selected) == 1


def _intradoc_delete_target_resolvable(
    route: WorkerRoute,
    routing_context: dict[str, Any] | None,
    *,
    store: Any | None = None,
    project_id: str | None = None,
) -> bool:
    if route.target_id:
        return True
    if route.root_id:
        return True
    if store is not None and project_id and routing_context is not None:
        from app.agents.routing.dispatch_context import dispatch_root_id

        snap = {**routing_context, "supervisor_decision": route.model_dump()}
        return dispatch_root_id(snap, store=store, project_id=project_id) is not None
    selected = (routing_context or {}).get("selected_node_ids") or []
    return len(selected) == 1


def _scope_force_rewrite(
    custom_fields: dict[str, Any],
    routing_context: dict[str, Any] | None,
) -> bool:
    planning = (routing_context or {}).get("planning_contract") or {}
    if planning.get("force_project_scope"):
        return True
    for key in ("force_scope_rewrite", "force_project_scope"):
        val = (custom_fields or {}).get(key)
        if val is True or str(val or "").lower() in ("1", "true", "yes"):
            return True
    return False


def _apply_scope_route_fields(
    route: WorkerRoute,
    custom_fields: dict[str, Any],
    routing_context: dict[str, Any] | None,
) -> WorkerRoute:
    if (
        route.worker != "project_scope"
        or route.intent not in PROJECT_SCOPE_DISPATCH_INTENTS
        or not route.dispatch
    ):
        return route
    if _scope_force_rewrite(custom_fields, routing_context):
        return route.model_copy(update={"scope_force_rewrite": True})
    return route


def _apply_intradoc_ingest_mode(
    route: WorkerRoute,
    custom_fields: dict[str, Any],
) -> WorkerRoute:
    if route.worker != "intradoc" or route.intent != "create_intradoc":
        return route
    fields = custom_fields or {}
    raw = str(fields.get("raw_text") or "").strip()
    root_id = str(route.root_id or "").strip()
    if root_id and raw:
        return route.model_copy(update={"intradoc_ingest_mode": "anchor_root"})
    if str(route.source_reference or "").strip():
        return route.model_copy(update={"intradoc_ingest_mode": "url"})
    if raw:
        return route.model_copy(update={"intradoc_ingest_mode": "raw_text"})
    return route


def _apply_gist_ingest_mode(
    route: WorkerRoute,
    custom_fields: dict[str, Any],
) -> WorkerRoute:
    if route.worker != "gist" or route.intent != "create_gist":
        return route
    if _gist_title_body_commit_ready(route, custom_fields):
        return route.model_copy(update={"gist_ingest_mode": "title_body"})
    if str(route.source_reference or "").strip():
        return route.model_copy(update={"gist_ingest_mode": "url"})
    if str((custom_fields or {}).get("raw_text") or "").strip():
        return route.model_copy(update={"gist_ingest_mode": "raw_text"})
    return route


def _validate_task(
    route: WorkerRoute,
    *,
    utterance: str,
    custom_fields: dict[str, Any],
    session_jobs: dict[str, Any] | None,
    routing_context: dict[str, Any] | None = None,
    store: Any | None = None,
    project_id: str | None = None,
) -> ClarificationDetail | None:
    """Validate one materialized route before enqueue (jobs, sources, links)."""
    if (
        route.worker == "project_scope"
        and route.intent == "update_scope"
        and route.dispatch
        and (routing_context or {}).get("project_scope_status") == "unset"
    ):
        return ClarificationDetail(code="scope_update_requires_committed")

    if route.worker == "job_control" and route.intent in JOB_CONTROL_MUTATE_INTENTS:
        job_id = str(route.target_id or "")
        if not job_id or job_id not in _known_job_ids(session_jobs):
            return ClarificationDetail(
                code="job_id_unknown",
                detail={"job_id": job_id or None},
            )
        return None

    if route.intent in INGEST_SOURCE_INTENTS:
        if _gist_title_body_commit_ready(route, custom_fields):
            return None
        if _intradoc_create_allows_ingest_without_url(route, custom_fields):
            return None
        source = resolve_source_reference(
            utterance,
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

    if route.worker == "job_control" and route.intent == "job_status" and route.target_id:
        job_id = str(route.target_id)
        if job_id not in _known_job_ids(session_jobs):
            return ClarificationDetail(
                code="job_not_in_queue",
                detail={"job_id": job_id},
            )

    if route.worker == "link" and route.intent == "propose_link" and route.dispatch:
        from app.agents.jobs.job_chain_resolve import route_declares_chain

        if route.target_ids or str(route.target_id or "").strip():
            return ClarificationDetail(
                code="link_resolution",
                detail={"message": "propose_link must not include target_ids."},
            )
        if not route_declares_chain(route):
            return ClarificationDetail(
                code="link_resolution",
                detail={
                    "message": "propose_link requires defer or after_job_ids/after_affinity_keys."
                },
            )

    if (
        route.worker == "link"
        and route.intent == "create_link"
        and route.dispatch
        and not route.target_ids
        and not route.target_id
    ):
        return ClarificationDetail(
            code="link_resolution",
            detail={"message": "Supervisor plan missing link target_ids."},
        )

    if (
        route.worker == "link"
        and route.intent == "create_link"
        and route.dispatch
        and not route.defer
        and not _link_create_root_resolvable(
            route, routing_context, store=store, project_id=project_id
        )
    ):
        return ClarificationDetail(code="link_root_required")

    if (
        route.worker == "link"
        and route.intent == "create_link"
        and route.dispatch
        and store is not None
        and project_id
        and route.target_ids
    ):
        from app.agents.jobs.job_chain_resolve import link_route_awaits_predecessor_root
        from app.errors import NotFoundError
        from app.models import NodeKind

        rid = str(route.root_id or "").strip()
        if not rid:
            rid = str(
                _link_create_root_id(route, routing_context, store=store, project_id=project_id)
                or ""
            ).strip()
        if rid and rid in [str(t) for t in route.target_ids]:
            return ClarificationDetail(
                code="link_resolution",
                detail={"message": "create_link target_ids must not include the source ROOT."},
            )

        if link_route_awaits_predecessor_root(route):
            for target_id in route.target_ids:
                try:
                    target = store.get_node(str(target_id))
                except NotFoundError:
                    return ClarificationDetail(
                        code="link_resolution",
                        detail={"message": "Link target node not found in project."},
                    )
                if target.project_id != project_id or target.node_kind == NodeKind.CONCEPT_I:
                    return ClarificationDetail(
                        code="link_resolution",
                        detail={"message": "Invalid link target for ROOT placement."},
                    )
        else:
            root_id = _link_create_root_id(
                route, routing_context, store=store, project_id=project_id
            )
            target_err = _validate_link_create_targets(
                store, project_id=project_id, root_id=root_id, target_ids=route.target_ids
            )
            if target_err:
                return target_err

    if (
        route.worker == "link"
        and route.intent in ("delete_link", "update_link")
        and route.dispatch
        and not str(route.target_id or "").strip()
    ):
        return ClarificationDetail(code="link_edge_required")

    if (
        route.worker == "gist"
        and route.intent in ("update_gist", "delete_gist")
        and route.dispatch
        and not _gist_mutate_root_resolvable(
            route, routing_context, store=store, project_id=project_id
        )
    ):
        return ClarificationDetail(code="gist_root_required")

    if (
        route.worker == "intradoc"
        and route.intent == "update_intradoc"
        and route.dispatch
        and not _intradoc_update_target_resolvable(route, routing_context)
    ):
        return ClarificationDetail(code="intradoc_target_required")

    if (
        route.worker == "intradoc"
        and route.intent == "delete_intradoc"
        and route.dispatch
        and not _intradoc_delete_target_resolvable(
            route, routing_context, store=store, project_id=project_id
        )
    ):
        return ClarificationDetail(code="intradoc_delete_target_required")

    if (
        route.worker == "reorg"
        and route.intent in ("update_mutable", "delete_mutable")
        and route.dispatch
        and not str(route.target_id or "").strip()
    ):
        return ClarificationDetail(code="mutable_target_required")

    if (
        route.worker == "reorg"
        and route.intent == "approve_reorg"
        and route.dispatch
        and not str(route.target_id or "").strip()
    ):
        return ClarificationDetail(code="reorg_approval_required")

    if (
        route.worker == "reorg"
        and route.intent == "propose_reorg"
        and route.dispatch
        and not str(route.target_id or "").strip()
    ):
        return ClarificationDetail(code="reorg_hub_required")

    return None


def _link_create_root_id(
    route: WorkerRoute,
    routing_context: dict[str, Any] | None,
    *,
    store: Any | None,
    project_id: str | None,
) -> str | None:
    if route.root_id:
        return str(route.root_id)
    if store is not None and project_id and routing_context is not None:
        from app.agents.routing.dispatch_context import dispatch_root_id

        snap = {**routing_context, "supervisor_decision": route.model_dump()}
        rid = dispatch_root_id(snap, store=store, project_id=project_id)
        return str(rid) if rid else None
    return None


def _link_create_root_resolvable(
    route: WorkerRoute,
    routing_context: dict[str, Any] | None,
    *,
    store: Any | None = None,
    project_id: str | None = None,
) -> bool:
    return (
        _link_create_root_id(route, routing_context, store=store, project_id=project_id) is not None
    )


def _edge_id_between(
    store: Any,
    project_id: str,
    *,
    root_id: str,
    other_node_id: str,
) -> str | None:
    for edge in store.list_edges(project_id):
        pair = {edge.source_id, edge.target_id}
        if root_id in pair and other_node_id in pair:
            return str(edge.id)
    return None


def _resolve_link_edge_target_id(
    route: WorkerRoute,
    routing_context: dict[str, Any] | None,
    *,
    store: Any | None,
    project_id: str | None,
) -> str | None:
    tid = str(route.target_id or "").strip()
    if tid.startswith("edge_"):
        return tid
    root_id = _link_create_root_id(route, routing_context, store=store, project_id=project_id)
    other = tid
    if not other and route.target_ids:
        other = str(route.target_ids[0])
    if root_id and other and store is not None and project_id:
        return _edge_id_between(store, project_id, root_id=root_id, other_node_id=other)
    return None


def _validate_link_create_targets(
    store: Any,
    *,
    project_id: str,
    root_id: str | None,
    target_ids: list[str],
) -> ClarificationDetail | None:
    from app.errors import NotFoundError
    from app.models import NodeKind

    if not root_id:
        return ClarificationDetail(code="link_root_required")
    try:
        root = store.get_node(str(root_id))
    except NotFoundError:
        return ClarificationDetail(code="link_root_required")
    if root.project_id != project_id or root.node_kind.value != "ROOT":
        return ClarificationDetail(code="link_root_required")
    for target_id in target_ids:
        try:
            target = store.get_node(str(target_id))
        except NotFoundError:
            return ClarificationDetail(
                code="link_resolution",
                detail={"message": "Link target node not found in project."},
            )
        if target.project_id != project_id or target.node_kind == NodeKind.CONCEPT_I:
            return ClarificationDetail(
                code="link_resolution",
                detail={"message": "Invalid link target for ROOT placement."},
            )
        if target.id == root.id:
            continue
    return None


def _apply_link_route_fields(
    route: WorkerRoute,
    routing_context: dict[str, Any] | None,
    *,
    store: Any | None = None,
    project_id: str | None = None,
) -> WorkerRoute:
    if route.worker != "link" or not route.dispatch:
        return route
    if route.intent == "create_link":
        root_id = _link_create_root_id(route, routing_context, store=store, project_id=project_id)
        if root_id and not route.root_id:
            return route.model_copy(update={"root_id": root_id})
        return route
    if route.intent in ("delete_link", "update_link"):
        edge_id = _resolve_link_edge_target_id(
            route, routing_context, store=store, project_id=project_id
        )
        if edge_id:
            return route.model_copy(update={"target_id": edge_id})
    return route


def _apply_planning_link_targets(
    route: WorkerRoute,
    routing_context: dict[str, Any] | None,
) -> WorkerRoute:
    """Fill empty ``target_ids`` on ``create_link`` from ``planning_contract.link_target_ids``."""
    if route.worker != "link" or route.intent != "create_link" or route.target_ids:
        return route
    planning = (routing_context or {}).get("planning_contract") or {}
    ids = [str(x) for x in (planning.get("link_target_ids") or []) if x]
    if not ids:
        symbols = ((routing_context or {}).get("resolved_refs") or {}).get("symbols") or {}
        genesis = symbols.get("genesis")
        if genesis:
            ids = [str(genesis)]
    if ids:
        return route.model_copy(update={"target_ids": ids})
    return route


def _apply_source_resolution(
    route: WorkerRoute,
    *,
    utterance: str,
    custom_fields: dict[str, Any],
) -> WorkerRoute:
    if route.intent not in INGEST_SOURCE_INTENTS:
        return route
    source = resolve_source_reference(
        utterance,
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


def _multi_source_gate_violation(plan: SupervisorPlan, fields: dict[str, Any]) -> bool:
    """True when multiple URL fields need explicit per-source ``tasks``."""
    url_fields = ordered_field_references(fields)
    if len(url_fields) < 2:
        return False
    tasks = plan.tasks
    if len(tasks) >= 2:
        return False
    if not tasks:
        return bool(plan.reply)
    task = tasks[0]
    if task.worker == "conversation" and not task.dispatch and plan.reply:
        return True
    if not task.dispatch:
        return False
    if task.worker not in _INGEST_WORKERS | {"link", "reorg", "retrieval"}:
        return False
    return bool(task.source_field or task.source_reference)


def _plan_to_route(task: RouteTask) -> WorkerRoute:
    return WorkerRoute.model_validate(task.model_dump())


def _validate_conversation_task(tasks: list[RouteTask]) -> ClarificationDetail | None:
    """Require exactly one ``conversation`` row with ``dispatch=false``."""
    conv = [
        t
        for t in tasks
        if t.worker == "conversation" and t.intent == "conversation" and not t.dispatch
    ]
    if len(conv) != 1:
        return ClarificationDetail(code="conversation_task_required")
    brief = (conv[0].reply or conv[0].content or "").strip()
    if not brief:
        return ClarificationDetail(
            code="conversation_task_required",
            detail={"reason": "missing_reply_brief"},
        )
    return None


def materialize_dispatches(
    plan: SupervisorPlan,
    *,
    utterance: str,
    custom_fields: dict[str, Any] | None,
    session_jobs: dict[str, Any] | None,
    routing_context: dict[str, Any] | None = None,
    store: Any | None = None,
    project_id: str | None = None,
) -> MultiDispatchResult:
    """Validate Supervisor plan and emit one ``WorkerRoute`` per ``tasks`` row.

    Does not enqueue jobs or call workers. On failure returns ``clarification`` with a
    ``CLARIFICATION_CODES`` key (see ``build_turn_clarify``). On success ``decisions`` mirrors
    ``plan.tasks`` order (conversation row included for speak / utterance_facts).
    """
    fields = custom_fields or {}

    # --- Plan-level source_error (Python invoke or coded failures) ---
    # When ``source_error`` matches a clarification code (e.g. ``supervisor_invoke_failed``),
    # fail immediately. Optional top-level ``reply`` is passed as detail for Conversation.
    if plan.source_error and plan.source_error in CLARIFICATION_CODES:
        detail: dict[str, Any] = {}
        if (plan.reply or "").strip():
            detail["message"] = str(plan.reply).strip()
        return MultiDispatchResult(
            decisions=[],
            clarification=ClarificationDetail(
                code=str(plan.source_error),
                detail=detail,
            ),
        )

    tasks = list(plan.tasks)

    # --- Empty ``tasks`` ---
    # Legit: conversation-only via top-level ``reply`` and no workers → empty decisions, no clarify.
    # Clarify: multiple URL fields but Supervisor did not emit one task per source.
    # Clarify: non-coded ``source_error`` string with no tasks → ``supervisor_source_error``.
    if not tasks:
        if _multi_source_gate_violation(plan, fields):
            return MultiDispatchResult(
                decisions=[],
                clarification=ClarificationDetail(code="multi_source_plan_required"),
            )
        if plan.source_error:
            return MultiDispatchResult(
                decisions=[],
                clarification=ClarificationDetail(
                    code="supervisor_source_error",
                    detail={"message": str(plan.source_error)},
                ),
            )
        return MultiDispatchResult(decisions=[])

    # --- Non-empty ``tasks``: plan-shape gates (before per-row validation) ---
    if _multi_source_gate_violation(plan, fields):
        return MultiDispatchResult(
            decisions=[],
            clarification=ClarificationDetail(code="multi_source_plan_required"),
        )

    # Exactly one ``conversation`` / ``conversation`` row, ``dispatch=false``, non-empty brief.
    conv_err = _validate_conversation_task(tasks)
    if conv_err:
        return MultiDispatchResult(decisions=[], clarification=conv_err)

    planning = (routing_context or {}).get("planning_contract") or {}
    # Proactive job-completion turns: Supervisor may only plan the conversation brief.
    if planning.get("worker_completion"):
        specialists = [t for t in tasks if t.dispatch and t.worker != "conversation"]
        if specialists:
            return MultiDispatchResult(
                decisions=[],
                clarification=ClarificationDetail(code="completion_turn_no_dispatch"),
            )

    # Sequential chains: successor rows need defer / after_job_ids / after_affinity_keys.
    chain_err = _validate_tasks_chain(tasks)
    if chain_err:
        return MultiDispatchResult(decisions=[], clarification=chain_err)

    # --- Per-row: RouteTask → WorkerRoute, validate, resolve ingest sources ---
    routes: list[WorkerRoute] = []
    for task in tasks:
        route = _plan_to_route(task)
        route = _apply_planning_link_targets(route, routing_context)
        route = _apply_link_route_fields(
            route,
            routing_context,
            store=store,
            project_id=project_id,
        )
        error = _validate_task(
            route,
            utterance=utterance,
            custom_fields=fields,
            session_jobs=session_jobs,
            routing_context=routing_context,
            store=store,
            project_id=project_id,
        )
        if error:
            return MultiDispatchResult(decisions=[], clarification=error)
        # Fill normalized URL / fields on ingest rows when validation passed.
        route = _apply_source_resolution(
            route,
            utterance=utterance,
            custom_fields=fields,
        )
        route = _apply_gist_ingest_mode(route, fields)
        route = _apply_intradoc_ingest_mode(route, fields)
        route = _apply_scope_route_fields(route, fields, routing_context)
        if (
            route.worker == "gist"
            and route.intent == "create_gist"
            and route.dispatch
            and not route.gist_ingest_mode
        ):
            return MultiDispatchResult(
                decisions=[],
                clarification=ClarificationDetail(code="source_field_unreadable"),
            )
        if (
            route.worker == "intradoc"
            and route.intent == "create_intradoc"
            and route.dispatch
            and not route.intradoc_ingest_mode
        ):
            return MultiDispatchResult(
                decisions=[],
                clarification=ClarificationDetail(code="source_field_unreadable"),
            )
        routes.append(route)

    if not routes:
        return MultiDispatchResult(
            decisions=[],
            clarification=ClarificationDetail(code="tasks_empty"),
        )
    return MultiDispatchResult(decisions=routes)
