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


_GIST_UTTERANCE_MARKERS = (
    "summary",
    "summarize",
    "gist",
    "overview",
    "main findings",
    "short summary",
)


_INTRADOC_UTTERANCE_MARKERS = ("deep read", "staging", "intradoc", "source analysis")


def structural_raw_text_intradoc_fallback(
    decision: WorkerRoute,
    context: dict[str, Any] | None,
    utterance: str,
) -> WorkerRoute:
    """When canvas raw_text + root_id are present and user asks for a deep read, dispatch intradoc."""
    if decision.dispatch or decision.dispatch_tasks:
        return decision
    fields = (context or {}).get("custom_fields") or {}
    raw = str(fields.get("raw_text") or "").strip()
    root_id = fields.get("root_id")
    if not raw or not root_id:
        return decision
    lower = (utterance or "").casefold()
    if not any(marker in lower for marker in _INTRADOC_UTTERANCE_MARKERS):
        return decision
    return decision.model_copy(
        update={
            "worker": "intradoc",
            "intent": "source_analysis",
            "dispatch": True,
            "root_id": str(root_id),
            "source_error": None,
        }
    )


def structural_single_url_gist_fallback(
    decision: WorkerRoute,
    context: dict[str, Any] | None,
    utterance: str,
) -> WorkerRoute:
    """When Supervisor stayed in conversation but one URL field + gist intent, dispatch gist."""
    if decision.dispatch or decision.dispatch_tasks or decision.multi_action:
        return decision
    if decision.worker != "conversation":
        return decision
    fields = (context or {}).get("custom_fields") or {}
    rows = ordered_field_references(fields)
    if len(rows) != 1:
        return decision
    lower = (utterance or "").casefold()
    if not any(marker in lower for marker in _GIST_UTTERANCE_MARKERS):
        return decision
    field, ref = rows[0]
    return decision.model_copy(
        update={
            "worker": "gist",
            "intent": "source_summary",
            "dispatch": True,
            "source_field": field,
            "source_reference": ref,
            "source_error": None,
        }
    )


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


_LINK_INTENT_MARKERS = (
    "connect",
    "link",
    "linked",
    "hook",
    "attach",
    "placement",
    "place it",
    "get it connected",
    "connected to",
)


def _graph_candidates_map(context: dict[str, Any] | None) -> dict[str, dict[str, Any]]:
    return {
        str(node.get("id")): node
        for node in ((context or {}).get("graph_candidates") or [])
        if node.get("id")
    }


def link_targets_named_in_utterance(text: str, context: dict[str, Any] | None) -> list[str]:
    """Resolve placement targets when the user names a hub (e.g. Genesis) in the utterance."""
    lowered = (text or "").lower()
    if not any(marker in lowered for marker in _LINK_INTENT_MARKERS):
        return []
    targets: list[str] = []
    for node_id, node in _graph_candidates_map(context).items():
        if node.get("node_kind") in {"ROOT", "CONCEPT_I"}:
            continue
        title = (node.get("title") or "").strip().lower()
        node_key = node_id.lower()
        if (
            title
            and title in lowered
            or "genesis" in lowered
            and ("genesis" in title or "genesis" in node_key)
        ):
            targets.append(node_id)
    return list(dict.fromkeys(targets))


def _running_gist_jobs(context: dict[str, Any] | None) -> list[dict[str, Any]]:
    session = (context or {}).get("session_state") or {}
    open_status = {"running", "paused"}
    return [
        job
        for job in session.get("active_jobs") or []
        if str(job.get("worker")) == "gist" and str(job.get("status")) in open_status
    ]


def structural_gist_connect_target_priming(
    decision: WorkerRoute,
    context: dict[str, Any] | None,
    text: str,
) -> WorkerRoute:
    """Gist + named graph link target in the same turn → attach target_ids for companion expansion."""
    if decision.dispatch_tasks:
        return decision
    targets = link_targets_named_in_utterance(text, context)
    if not targets:
        return decision
    if decision.worker != "gist" or not decision.dispatch:
        return decision
    candidates = _graph_candidates_map(context)
    existing = _link_placement_target_ids(decision, candidates)
    merged = list(dict.fromkeys(existing + [t for t in targets if t not in existing]))
    if not merged:
        return decision
    return decision.model_copy(update={"target_ids": merged})


def structural_running_gist_link_repair(
    decision: WorkerRoute,
    context: dict[str, Any] | None,
    text: str,
) -> WorkerRoute:
    """Follow-up connect while gist runs → pending link blocked on that gist (not retrieval/conversation)."""
    if decision.dispatch_tasks:
        return decision
    targets = link_targets_named_in_utterance(text, context)
    running = _running_gist_jobs(context)
    if not targets or not running:
        return decision
    gist_id = str(running[-1]["job_id"])

    if decision.worker == "link" and decision.dispatch:
        if decision.defer or decision.after_job_ids:
            return decision
        return decision.model_copy(
            update={
                "target_ids": targets or list(decision.target_ids or []),
                "defer": True,
                "after_job_ids": [gist_id],
                "source_error": None,
            }
        )

    if decision.worker in {"retrieval", "conversation"} or (
        decision.worker == "gist" and not decision.dispatch
    ):
        return WorkerRoute(
            worker="link",
            intent="link",
            dispatch=True,
            target_ids=targets,
            defer=True,
            after_job_ids=[gist_id],
            reply=None,
            source_error=None,
        )
    return decision


def _link_placement_target_ids(
    decision: WorkerRoute,
    candidates: dict[str, dict[str, Any]],
) -> list[str]:
    targets: list[str] = []
    for raw_id in decision.target_ids or []:
        node_id = str(raw_id)
        if node_id not in targets:
            targets.append(node_id)
    if decision.target_id:
        node_id = str(decision.target_id)
        if node_id not in targets:
            targets.append(node_id)
    misplaced = decision.root_id
    if misplaced:
        node = candidates.get(str(misplaced))
        if node and node.get("node_kind") not in {"ROOT", "CONCEPT_I"}:
            node_id = str(misplaced)
            if node_id not in targets:
                targets.append(node_id)
    return targets


def _gist_then_link_dispatch_tasks(
    decision: WorkerRoute,
    context: dict[str, Any] | None,
) -> list[DispatchTask]:
    candidates = {
        str(node.get("id")): node
        for node in ((context or {}).get("graph_candidates") or [])
        if node.get("id")
    }
    tasks: list[DispatchTask] = []
    if decision.worker not in {"gist", "intradoc"} or not decision.dispatch:
        return tasks
    tasks.append(
        DispatchTask(
            worker=decision.worker,
            intent=decision.intent,
            dispatch=True,
            source_field=decision.source_field,
            source_reference=decision.source_reference,
            title=decision.title,
            content=decision.content,
        )
    )
    targets = _link_placement_target_ids(decision, candidates)
    link_root: str | None = None
    if decision.root_id and candidates.get(str(decision.root_id), {}).get("node_kind") == "ROOT":
        link_root = str(decision.root_id)
    if not targets:
        return tasks
    tasks.append(
        DispatchTask(
            worker="link",
            intent="link",
            dispatch=True,
            root_id=link_root,
            target_ids=targets,
            defer=decision.defer,
            after_job_ids=list(decision.after_job_ids or []) or None,
            after_affinity_keys=list(decision.after_affinity_keys or []) or None,
        )
    )
    return tasks


def structural_gist_link_companion_expansion(
    decision: WorkerRoute,
    context: dict[str, Any] | None,
) -> WorkerRoute:
    """Gist (+ link targets on the same route) → dispatch_tasks even when multi_action is false."""
    if decision.dispatch_tasks:
        return decision
    tasks = _gist_then_link_dispatch_tasks(decision, context)
    if len(tasks) < 2:
        return decision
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


def structural_multi_action_dispatch_expansion(
    decision: WorkerRoute,
    context: dict[str, Any] | None,
) -> WorkerRoute:
    """When multi_action is set but dispatch_tasks is empty, expand from structured route fields."""
    if decision.dispatch_tasks:
        return decision
    if not decision.multi_action:
        return decision

    tasks = _gist_then_link_dispatch_tasks(decision, context)
    if len(tasks) < 2:
        return decision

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


def should_append_supervisor_reply(decision: WorkerRoute, *, had_executable_tasks: bool) -> bool:
    """Narrow clarify only when tasks were dispatched and reply supplements partial plan."""
    if not had_executable_tasks or not decision.reply:
        return False
    return bool(decision.dispatch_tasks)
