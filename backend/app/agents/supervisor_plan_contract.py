"""Structural checks for Supervisor multi-action planning (no utterance regex)."""

from __future__ import annotations

from typing import Any

from app.agents.dispatch_materializer import ordered_field_references
from app.config import settings
from app.llm.schemas import DispatchTask, WorkerRoute

_SOURCE_WORKERS = frozenset({"gist", "intradoc", "link", "reorg", "retrieval"})


def routing_binding_hints(context: dict[str, Any] | None) -> dict[str, Any]:
    fields = (context or {}).get("custom_fields") or {}
    session = (context or {}).get("session_state") or {}
    url_field_rows = [
        {"field": name, "reference": ref} for name, ref in ordered_field_references(fields)
    ]
    job_rows: list[dict[str, str]] = []
    for bucket in ("active_jobs", "recent_jobs"):
        for job in session.get(bucket) or []:
            job_id = job.get("job_id")
            if not job_id:
                continue
            job_rows.append(
                {
                    "job_id": str(job_id),
                    "worker": str(job.get("worker") or ""),
                    "status": str(job.get("status") or ""),
                    "label": str(job.get("label") or "")[:120],
                }
            )
    crowded = (context or {}).get("reorg_hub_candidates") or []
    return {
        "url_field_rows": url_field_rows,
        "job_rows": job_rows,
        "crowded_hub_rows": crowded,
    }


def _url_count(context: dict[str, Any] | None) -> int:
    fields = (context or {}).get("custom_fields") or {}
    return len(ordered_field_references(fields))


def _active_job_count(context: dict[str, Any] | None) -> int:
    session = (context or {}).get("session_state") or {}
    return len(session.get("active_jobs") or [])


def plan_incomplete(decision: WorkerRoute, context: dict[str, Any] | None) -> bool:
    """True when Supervisor output likely failed multi-action planning (for tests/guardrails)."""
    tasks = decision.dispatch_tasks or []
    if tasks:
        return False

    if decision.fan_out_same_worker and decision.dispatch and decision.worker in _SOURCE_WORKERS:
        return False

    if decision.multi_action and not tasks and not decision.fan_out_same_worker:
        return True

    url_count = _url_count(context)
    if url_count >= 2:
        if decision.worker == "conversation" and not decision.dispatch and decision.reply:
            return True
        if (
            decision.dispatch
            and decision.worker in _SOURCE_WORKERS
            and (decision.source_field or decision.source_reference)
        ):
            return True

    return bool(
        _active_job_count(context) >= 2
        and decision.worker == "job_control"
        and decision.intent == "job_control"
        and not tasks
    )


def supervisor_completion_floor() -> int:
    """Minimum completion budget for WorkerRoute JSON."""
    explicit = int(getattr(settings, "SUPERVISOR_COMPLETION_FLOOR", 0) or 0)
    if explicit > 0:
        return explicit
    name = (settings.LLM_MODEL_NAME or "").lower()
    if "3-3b" in name or "3b" in name:
        return 768
    return 1024


def supervisor_completion_cap() -> int:
    return int(getattr(settings, "SUPERVISOR_COMPLETION_MAX_TOKENS", 2048) or 2048)


def structural_pinned_root_single_target_link(
    fields: dict[str, Any],
    context: dict[str, Any] | None,
) -> WorkerRoute | None:
    """When root_id is pinned and graph_candidates expose exactly one other link target."""
    root_id = fields.get("root_id")
    if not root_id:
        return None
    root_s = str(root_id)
    candidates = (context or {}).get("graph_candidates") or []
    if not any(c.get("id") == root_s and c.get("node_kind") == "ROOT" for c in candidates):
        return None
    others = [
        c
        for c in candidates
        if c.get("id")
        and str(c.get("id")) != root_s
        and c.get("node_kind") in {"CONCEPT_M", "INSIGHT"}
        and not str(c.get("id")).startswith("genesis_")
    ]
    if len(others) != 1:
        return None
    return WorkerRoute(
        worker="link",
        intent="link",
        dispatch=True,
        root_id=root_s,
        target_ids=[str(others[0]["id"])],
        reply=None,
    )


def repair_status_only_route(decision: WorkerRoute, text: str) -> WorkerRoute:
    """Status questions must not become job_control pause/resume/cancel."""
    lower = (text or "").casefold()
    if not any(
        phrase in lower for phrase in ("status", "progress", "still running", "status check")
    ):
        return decision
    if any(verb in lower for verb in ("pause", "resume", "cancel", "delete", "abort")):
        return decision
    if " stop " in f" {lower} " or lower.startswith("stop "):
        return decision
    if decision.worker != "job_control" and decision.intent != "job_control":
        return decision
    return WorkerRoute(
        worker="conversation",
        intent="status",
        dispatch=False,
        job_action=None,
        target_id=decision.target_id,
    )


def repair_job_control_targets(
    decision: WorkerRoute, context: dict[str, Any] | None
) -> WorkerRoute:
    """Fill target_id when exactly one active dock job and job_control omits it."""
    if decision.worker != "job_control" and decision.intent != "job_control":
        return decision
    if decision.target_id or not decision.job_action:
        return decision
    session = (context or {}).get("session_state") or {}
    active = session.get("active_jobs") or []
    if len(active) != 1:
        return decision
    job_id = active[0].get("job_id")
    if not job_id:
        return decision
    return decision.model_copy(update={"target_id": str(job_id)})


def supervisor_max_tokens(context: dict[str, Any] | None) -> int:
    url_count = _url_count(context)
    job_count = _active_job_count(context)
    scale = max(url_count, job_count, len((context or {}).get("custom_fields") or {}))
    if scale < 2:
        return supervisor_completion_floor()
    scaled = min(supervisor_completion_cap(), max(768, 160 * scale))
    floor = supervisor_completion_floor()
    if scale >= 2:
        floor = max(floor, 1024)
    return min(supervisor_completion_cap(), max(scaled, floor))


def structural_multi_url_dispatch_fallback(
    decision: WorkerRoute,
    context: dict[str, Any] | None,
) -> WorkerRoute:
    """When Supervisor collapsed multi-URL work into conversation, expand from binding hints only."""
    if decision.dispatch_tasks or decision.fan_out_same_worker:
        return decision
    fields = (context or {}).get("custom_fields") or {}
    rows = ordered_field_references(fields)
    if len(rows) < 2 or decision.dispatch_tasks:
        return decision
    should_expand = plan_incomplete(decision, context) or (
        len(rows) >= 2 and decision.worker == "conversation" and not decision.dispatch
    )
    if not should_expand:
        return decision
    tasks: list[DispatchTask] = []
    for index, (field, ref) in enumerate(rows):
        if len(rows) >= 3 and index == len(rows) - 1:
            worker, intent = "intradoc", "source_analysis"
        else:
            worker, intent = "gist", "source_summary"
        tasks.append(
            DispatchTask(
                worker=worker,
                intent=intent,
                dispatch=True,
                source_field=field,
                source_reference=ref,
            )
        )
    return decision.model_copy(
        update={
            "worker": "conversation",
            "intent": "conversation",
            "dispatch": False,
            "multi_action": True,
            "dispatch_tasks": tasks,
            "reply": None,
            "source_error": None,
            "source_field": None,
            "source_reference": None,
        }
    )


def _link_targets_from_route(decision: WorkerRoute) -> list[str]:
    targets: list[str] = []
    for raw_id in decision.target_ids or []:
        node_id = str(raw_id)
        if node_id not in targets:
            targets.append(node_id)
    if decision.target_id:
        node_id = str(decision.target_id)
        if node_id not in targets:
            targets.append(node_id)
    return targets


_LINK_TARGET_NODE_KINDS = frozenset({"CONCEPT_M", "INSIGHT", "HUB"})


def _link_targets_from_context_hints(
    decision: WorkerRoute,
    context: dict[str, Any] | None,
) -> list[str]:
    """Field- and UI-driven link targets (no utterance matching)."""
    explicit = _link_targets_from_route(decision)
    if explicit:
        return explicit
    ctx = context or {}
    selected = [str(node_id) for node_id in (ctx.get("selected_node_ids") or []) if node_id]
    if selected:
        return list(dict.fromkeys(selected))
    if not ctx.get("dock_turn"):
        return []
    candidates = ctx.get("graph_candidates") or []
    if not isinstance(candidates, list) or len(candidates) != 1:
        return []
    node = candidates[0] or {}
    node_id = node.get("id")
    if not node_id:
        return []
    if str(node.get("node_kind") or "") not in _LINK_TARGET_NODE_KINDS:
        return []
    return [str(node_id)]


def structural_expand_dual_worker_from_route_targets(
    decision: WorkerRoute,
    context: dict[str, Any] | None,
) -> WorkerRoute:
    """When Supervisor sets link targets on a gist/intradoc route, expand to dispatch_tasks."""
    if decision.dispatch_tasks:
        return decision
    if decision.worker not in {"gist", "intradoc"} or not decision.dispatch:
        return decision
    targets = _link_targets_from_context_hints(decision, context)
    if not targets:
        return decision
    candidates = {
        str(node.get("id")): node
        for node in ((context or {}).get("graph_candidates") or [])
        if node.get("id")
    }
    link_root: str | None = None
    if decision.root_id and candidates.get(str(decision.root_id), {}).get("node_kind") == "ROOT":
        link_root = str(decision.root_id)
    tasks = [
        DispatchTask(
            worker=decision.worker,
            intent=decision.intent,
            dispatch=True,
            source_field=decision.source_field,
            source_reference=decision.source_reference,
            title=decision.title,
            content=decision.content,
        ),
        DispatchTask(
            worker="link",
            intent="link",
            dispatch=True,
            root_id=link_root,
            target_ids=targets,
            defer=True,
            after_job_ids=list(decision.after_job_ids or []) or None,
            after_affinity_keys=list(decision.after_affinity_keys or [decision.worker]),
        ),
    ]
    return decision.model_copy(
        update={
            "worker": "conversation",
            "intent": "conversation",
            "dispatch": False,
            "dispatch_tasks": tasks,
            "multi_action": True,
            "reply": decision.reply,
            "source_error": None,
        }
    )


def structural_block_phantom_reorg(
    decision: WorkerRoute,
    context: dict[str, Any] | None,
) -> WorkerRoute:
    """Do not dispatch reorg when binding hints list no crowded hubs."""
    if decision.worker != "reorg" or not decision.dispatch:
        return decision
    if decision.dispatch_tasks:
        blocked = False
        for task in decision.dispatch_tasks:
            if task.worker == "reorg" and task.dispatch:
                blocked = True
                break
        if not blocked:
            return decision
    hints = routing_binding_hints(context)
    crowded = hints.get("crowded_hub_rows") or []
    if crowded:
        return decision
    if decision.dispatch_tasks:
        filtered = [t for t in decision.dispatch_tasks if not (t.worker == "reorg" and t.dispatch)]
        if len(filtered) == len(decision.dispatch_tasks):
            return decision
        return decision.model_copy(update={"dispatch_tasks": filtered})
    return WorkerRoute(
        worker="conversation",
        intent="conversation",
        dispatch=False,
        reply=decision.reply,
        source_error=None,
    )


def reconcile_primary_worker_dispatch_tasks(decision: WorkerRoute) -> WorkerRoute:
    """When Supervisor lists dispatch_tasks but omits the primary gist/intradoc action."""
    if decision.worker not in {"gist", "intradoc"} or not decision.dispatch:
        return decision
    tasks = list(decision.dispatch_tasks or [])
    if not tasks or any(t.worker == decision.worker for t in tasks):
        return decision
    tasks.insert(
        0,
        DispatchTask(
            worker=decision.worker,
            intent=decision.intent,
            dispatch=True,
            source_field=decision.source_field,
            source_reference=decision.source_reference,
            title=decision.title,
            content=decision.content,
        ),
    )
    return decision.model_copy(
        update={
            "dispatch_tasks": tasks,
            "multi_action": True,
            "worker": "conversation",
            "intent": "conversation",
            "dispatch": False,
        }
    )


def should_append_supervisor_reply(decision: WorkerRoute, *, had_executable_tasks: bool) -> bool:
    """Narrow clarify only when tasks were dispatched and reply supplements partial plan."""
    if not had_executable_tasks or not decision.reply:
        return False
    return bool(decision.dispatch_tasks)
