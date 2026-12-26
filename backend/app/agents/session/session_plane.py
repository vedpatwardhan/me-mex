"""Session plane: briefing, transcript, observer ingest (04 §12.4)."""

from __future__ import annotations

import threading
import time
from contextlib import contextmanager
from typing import Any

from app.agents.hitl.workflow_agent import run_workflow_agent
from app.agents.jobs import job_runtime
from app.agents.routing.context_preprocessor import project_scope_complete
from app.agents.session.briefing import SessionBriefing
from app.agents.session.session_events import publish_session_event
from app.agents.turn.conversation_utterance import (
    EMERGENCY_FALLBACK,
    UtteranceIntent,
    build_conversation_turn,
    invoke_conversation_utterance,
)
from app.config import settings
from app.db import Store, ToolContext, get_store
from app.errors import NotFoundError
from app.services.checkpoints import JsonCheckpointStore
from app.tools import dock as dock_tools

_checkpoint = JsonCheckpointStore()
_checkpoint_lock = threading.RLock()


def _checkpoint_for(thread_id: str) -> dict[str, Any]:
    """Load the JSON checkpoint dict for a thread (empty dict if missing)."""
    with _checkpoint_lock:
        return _checkpoint.load(thread_id) or {}


@contextmanager
def _update_checkpoint(thread_id: str):
    """Yield mutable checkpoint state and persist it on context exit."""
    with _checkpoint_lock:
        state = _checkpoint_for(thread_id)
        yield state
        _checkpoint.save(thread_id, state)


def save_dock_turn_projection(thread_id: str, projection: dict[str, Any]) -> None:
    """Persist LangGraph dock-turn debug projection on the thread checkpoint."""
    with _update_checkpoint(thread_id) as state:
        state["dock_turn_projection"] = dict(projection)


def write_dock_turn_projection(thread_id: str, *, state: dict[str, Any]) -> None:
    """Project LangGraph turn fields onto the session checkpoint (debug / UI)."""
    turn_context = state.get("turn_context") or {}
    decision = state.get("supervisor_decision") or {}
    raw_tasks = decision.get("tasks") if isinstance(decision, dict) else []
    supervisor_tasks = [
        {
            "worker": row.get("worker"),
            "intent": row.get("intent"),
            "dispatch": row.get("dispatch"),
        }
        for row in raw_tasks
        if isinstance(row, dict)
    ]
    projection = {
        "resolved_refs": turn_context.get("resolved_refs"),
        "supervisor_pass": state.get("supervisor_pass"),
        "supervisor_tasks": supervisor_tasks or None,
        "turn_outcome": state.get("turn_outcome"),
    }
    save_dock_turn_projection(
        thread_id,
        {k: v for k, v in projection.items() if v is not None},
    )


def append_transcript_turn(thread_id: str, *, role: str, text: str) -> None:
    """Append one dialogue line to the bounded transcript stored in the thread checkpoint."""
    with _update_checkpoint(thread_id) as state:
        transcript: list[dict[str, str]] = list(state.get("transcript") or [])
        transcript.append(
            {"role": role, "text": (text or "")[: settings.TRANSCRIPT_TURN_MAX_CHARS]}
        )
        state["transcript"] = transcript[-settings.TRANSCRIPT_MAX_TURNS :]


def _transcript_turn_ids_in_window(transcript: list[dict[str, Any]]) -> set[str]:
    return {
        str(turn.get("turn_id"))
        for turn in transcript[-settings.TRANSCRIPT_MAX_TURNS :]
        if turn.get("turn_id")
    }


def prune_ref_bindings(
    entries: list[dict[str, Any]],
    transcript: list[dict[str, Any]],
    *,
    allow_turn_ids: set[str] | frozenset[str] | None = None,
) -> list[dict[str, Any]]:
    """Drop bindings whose turn_id no longer appears in the retained transcript."""
    allowed = _transcript_turn_ids_in_window(transcript)
    if allow_turn_ids:
        allowed = allowed | {str(t).strip() for t in allow_turn_ids if str(t).strip()}
    if not allowed:
        return entries[-settings.TRANSCRIPT_MAX_TURNS :]
    return [e for e in entries if str(e.get("turn_id") or "") in allowed]


def _pruned_ref_binding_entries(thread_id: str) -> list[dict[str, Any]]:
    ckpt = _checkpoint_for(thread_id)
    transcript = list(ckpt.get("transcript") or [])
    return prune_ref_bindings(list(ckpt.get("ref_bindings") or []), transcript)


def load_ref_bindings_by_name(thread_id: str) -> dict[str, str]:
    """Name→node_id bindings still valid for the current transcript window."""
    out: dict[str, str] = {}
    for entry in _pruned_ref_binding_entries(thread_id):
        name = str(entry.get("name") or "").strip()
        node_id = str(entry.get("node_id") or "").strip()
        if name and node_id:
            out[name] = node_id
    return out


def load_ref_node_ids(thread_id: str) -> list[str]:
    """All node ids referenced in the transcript window (any binding source)."""
    seen: list[str] = []
    for entry in _pruned_ref_binding_entries(thread_id):
        node_id = str(entry.get("node_id") or "").strip()
        if node_id and node_id not in seen:
            seen.append(node_id)
    return seen


def _latest_transcript_turn_id(transcript: list[dict[str, Any]]) -> str:
    for turn in reversed(transcript):
        tid = str(turn.get("turn_id") or "").strip()
        if tid:
            return tid
    return ""


def _pending_turn_id(state: dict[str, Any]) -> str:
    pending = state.get("pending_turn")
    if not isinstance(pending, dict):
        return ""
    return str(pending.get("turn_id") or "").strip()


def _upsert_ref_ledger_in_state(
    state: dict[str, Any],
    turn_id: str,
    entries: list[dict[str, Any]],
) -> None:
    turn_id = str(turn_id or "").strip()
    if not turn_id or not entries:
        return
    transcript = list(state.get("transcript") or [])
    ledger = list(state.get("ref_bindings") or [])
    for raw in entries:
        name = str(raw.get("name") or "").strip()
        node_id = str(raw.get("node_id") or "").strip()
        origin = str(raw.get("origin") or "").strip()
        if not name and not node_id:
            continue
        if name:
            ledger = [e for e in ledger if str(e.get("name") or "").strip() != name]
        if node_id and origin in {"graph_write", "ui_pin", "dispatch_source"}:
            ledger = [e for e in ledger if str(e.get("node_id") or "").strip() != node_id]
        row: dict[str, Any] = {"turn_id": turn_id, "origin": origin or "resolved"}
        if name:
            row["name"] = name
        if node_id:
            row["node_id"] = node_id
        for key in ("source_url", "worker", "node_kind"):
            val = raw.get(key)
            if val is not None and str(val).strip():
                row[key] = str(val).strip()[:180]
        ledger.append(row)
    state["ref_bindings"] = prune_ref_bindings(
        ledger,
        transcript,
        allow_turn_ids=frozenset({turn_id}),
    )


def upsert_ref_ledger_entries(
    thread_id: str,
    turn_id: str,
    entries: list[dict[str, Any]],
) -> None:
    """Single writer for ``ref_bindings`` rows (pruned to transcript window)."""
    if not thread_id or not str(turn_id or "").strip() or not entries:
        return
    with _update_checkpoint(thread_id) as state:
        _upsert_ref_ledger_in_state(state, str(turn_id).strip(), entries)


def record_ref_node_entries(
    thread_id: str,
    *,
    turn_id: str,
    nodes: list[dict[str, str]],
) -> None:
    """Register graph nodes in the session ref ledger (title as name when present)."""
    upsert_ref_ledger_entries(
        thread_id,
        turn_id,
        [
            {
                "node_id": str(node.get("id") or "").strip(),
                "name": str(node.get("title") or "").strip(),
                "node_kind": str(node.get("node_kind") or "").strip(),
                "origin": "graph_write",
            }
            for node in nodes
            if str(node.get("id") or "").strip()
        ],
    )


def record_ref_bindings(
    thread_id: str,
    *,
    turn_id: str,
    by_name: dict[str, str],
) -> None:
    """Persist name bindings from a resolve pass (tests / legacy callers)."""
    upsert_ref_ledger_entries(
        thread_id,
        turn_id,
        [
            {"name": str(name).strip(), "node_id": str(node_id).strip(), "origin": "resolved"}
            for name, node_id in by_name.items()
            if str(name).strip() and str(node_id).strip()
        ],
    )


def flush_turn_ref_ledger(
    thread_id: str,
    turn_id: str,
    resolved_refs: dict[str, Any],
    *,
    store: Store,
    project_id: str,
) -> None:
    """Persist this turn's UI pins and fresh resolve bindings at turn finalize."""
    turn_id = str(turn_id or "").strip()
    if not thread_id or not turn_id or not resolved_refs:
        return
    entries: list[dict[str, Any]] = []
    seen_nodes: set[str] = set()
    ui = [str(x).strip() for x in (resolved_refs.get("ui_selected") or []) if str(x).strip()]
    for nid in ui:
        name = ""
        node_kind = ""
        try:
            node = store.get_node(nid)
        except NotFoundError:
            continue
        if node.project_id != project_id:
            continue
        name = node.title[:180]
        node_kind = node.node_kind.value
        entries.append({"node_id": nid, "name": name, "node_kind": node_kind, "origin": "ui_pin"})
        seen_nodes.add(nid)
    for name, nid in (resolved_refs.get("bindings_this_turn") or {}).items():
        n = str(name).strip()
        i = str(nid).strip()
        if n and i:
            entries.append({"name": n, "node_id": i, "origin": "resolved"})
            seen_nodes.add(i)
    upsert_ref_ledger_entries(thread_id, turn_id, entries)


def merge_persisted_custom_fields(
    thread_id: str,
    incoming: dict[str, Any] | None,
) -> dict[str, Any]:
    """Merge checkpoint-stored custom fields with this turn's incoming map."""
    with _checkpoint_lock:
        state = _checkpoint.load(thread_id) or {}
    stored = dict(state.get("persisted_custom_fields") or {})
    inc = dict(incoming or {})
    merged = {**stored, **inc}
    for name, value in list(merged.items()):
        if name == "raw_text" or value is None or value == "":
            merged.pop(name, None)
    return merged


def persisted_custom_fields_for_checkpoint(fields: dict[str, Any] | None) -> dict[str, Any]:
    """Normalize custom fields written to ``persisted_custom_fields`` on turn commit."""
    return {
        str(name): str(value)[:2000]
        for name, value in (fields or {}).items()
        if name != "raw_text" and value is not None and str(value).strip() != ""
    }


def persisted_url_fields_for_checkpoint(fields: dict[str, Any] | None) -> dict[str, Any]:
    """Alias for ``persisted_custom_fields_for_checkpoint`` (all fields persist, not URLs only)."""
    return persisted_custom_fields_for_checkpoint(fields)


def build_routing_hints(thread_id: str) -> dict[str, Any]:
    """Bounded session snapshot for routing (turns, graph touches, current source)—not NL memory."""
    with _checkpoint_lock:
        state = _checkpoint_for(thread_id)
    turns = [
        {
            "role": str(turn.get("role") or ""),
            "text": str(turn.get("text") or "")[: settings.ROUTING_MEMORY_TURN_MAX_CHARS],
        }
        for turn in (state.get("transcript") or [])[-settings.ROUTING_MEMORY_RECENT_TURNS :]
        if turn.get("role") in {"user", "assistant"} and turn.get("text")
    ]
    graph_changes = list(state.get("recent_graph_changes") or [])[
        -settings.ROUTING_MEMORY_GRAPH_CHANGES :
    ]
    focus_root = next(
        (
            node
            for change in reversed(graph_changes)
            for node in reversed(change.get("nodes", []))
            if node.get("node_kind") == "ROOT"
        ),
        None,
    )
    summary = "; ".join(
        f"{change.get('operation', 'updated')} {node.get('node_kind', 'node')} "
        f"'{node.get('title', '')}' (id={node.get('id')})"
        for change in graph_changes
        for node in change.get("nodes", [])
    )
    return {
        "summary": summary[: settings.ROUTING_MEMORY_SUMMARY_MAX_CHARS],
        "recent_graph_changes": graph_changes,
        "recent_turns": turns,
        "focus_root": focus_root,
        "current_source": state.get("current_source"),
    }


def record_routing_source(
    thread_id: str,
    *,
    worker: str,
    source_url: str | None,
    title: str | None = None,
    root_id: str | None = None,
    turn_id: str | None = None,
) -> None:
    """Remember the source currently being processed, including whether it has a ROOT."""
    url = source_url or ""
    title_s = (title or "")[:180]
    root_s = root_id or ""
    with _update_checkpoint(thread_id) as state:
        state["current_source"] = {
            "worker": worker,
            "source_url": url,
            "title": title_s,
            "root_id": root_s,
        }
        effective_turn = (
            str(turn_id or "").strip()
            or _pending_turn_id(state)
            or _latest_transcript_turn_id(list(state.get("transcript") or []))
        )
        if effective_turn and (url or title_s or root_s):
            _upsert_ref_ledger_in_state(
                state,
                effective_turn,
                [
                    {
                        "name": title_s or url[:180],
                        "node_id": root_s,
                        "source_url": url,
                        "worker": worker,
                        "origin": "dispatch_source",
                    }
                ],
            )


def _bind_current_source_root_from_commit(
    state: dict[str, Any],
    nodes: list[dict[str, str]],
) -> str:
    """Set ``current_source.root_id`` when an in-flight source URL gains a committed ROOT."""
    current = state.get("current_source")
    if not isinstance(current, dict) or current.get("root_id"):
        return ""
    source_url = str(current.get("source_url") or "").strip()
    if not source_url:
        return ""
    for node in nodes:
        if node.get("node_kind") != "ROOT":
            continue
        node_uri = str(node.get("source_uri") or "").strip()
        node_id = str(node.get("id") or "").strip()
        if node_id and node_uri and node_uri == source_url:
            state["current_source"] = {**current, "root_id": node_id}
            bindings = list(state.get("ref_bindings") or [])
            for entry in bindings:
                if str(entry.get("origin") or "") != "dispatch_source":
                    continue
                if str(entry.get("source_url") or "").strip() != source_url:
                    continue
                entry["node_id"] = node_id
            state["ref_bindings"] = bindings
            return node_id
    return ""


def record_recent_graph_change(
    *,
    store,
    project_id: str,
    thread_id: str,
    operation: str,
    payload: dict[str, Any] | None,
    result: dict[str, Any],
    turn_id: str | None = None,
) -> None:
    """Persist exact graph node references from an approved graph change."""
    payload = payload or {}
    node_ids: list[str] = []
    if operation == "placement":
        node_ids.extend([payload.get("root_id"), *(result.get("edges") or [])])
    else:
        created = result.get("result") or result
        root_id = created.get("root_id")
        if root_id:
            node_ids.append(root_id)
        node_ids.extend(created.get("node_ids") or [])
        node_ids.extend(created.get("concept_ids") or [])
        node_ids.extend(
            created.get(key)
            for key in ("node_id", "parent_id", "new_hub_id", "merged_into", "target_id")
            if created.get(key)
        )

    nodes: list[dict[str, str]] = []
    seen: set[str] = set()
    for node_id in node_ids:
        if not node_id or str(node_id) in seen:
            continue
        seen.add(str(node_id))
        try:
            node = store.get_node(str(node_id))
        except NotFoundError:  # Stale/deleted graph references should not break approval.
            continue
        if node.project_id != project_id:
            continue
        node_record = {"id": node.id, "title": node.title[:180], "node_kind": node.node_kind.value}
        if node.node_kind.value == "ROOT" and node.source_uri:
            node_record["source_uri"] = node.source_uri
        nodes.append(node_record)
        if len(nodes) == 8:
            break
    if not nodes:
        return

    with _update_checkpoint(thread_id) as state:
        _bind_current_source_root_from_commit(state, nodes)
        changes = list(state.get("recent_graph_changes") or [])
        changes.append({"operation": operation, "nodes": nodes})
        state["recent_graph_changes"] = changes[-4:]
        effective_turn = (
            (turn_id or "").strip()
            or _pending_turn_id(state)
            or _latest_transcript_turn_id(list(state.get("transcript") or []))
        )
        if effective_turn and nodes:
            _upsert_ref_ledger_in_state(
                state,
                effective_turn,
                [
                    {
                        "node_id": str(node.get("id") or "").strip(),
                        "name": str(node.get("title") or "").strip(),
                        "node_kind": str(node.get("node_kind") or "").strip(),
                        "source_url": str(node.get("source_uri") or "").strip(),
                        "origin": "graph_write",
                    }
                    for node in nodes
                    if str(node.get("id") or "").strip()
                ],
            )


def resolve_job_records(
    thread_id: str,
    job_ids: list[str],
    action: str,
    *,
    approval_id: str | None = None,
) -> None:
    """Persist approval resolution into the checkpoint's job snapshots."""
    with _update_checkpoint(thread_id) as state:
        ids = set(job_ids)
        jobs = list(state.get("jobs") or [])
        for job in jobs:
            job_approval_id = job.get("approval_id") or job.get("recommendation_id")
            if job.get("job_id") not in ids and job_approval_id != approval_id:
                continue
            job["status"] = {
                "approve": "done",
                "dismiss": "dismissed",
                "cancel": "cancelled",
                "resolved": "resolved",
            }.get(action, "resolved")
            job["approval_resolution"] = action
            job["progress"] = {
                "approve": "approved",
                "dismiss": "dismissed",
                "cancel": "cancelled",
                "resolved": "approval resolved",
            }.get(action, "approval resolved")
        state["jobs"] = jobs[-30:]
        history: dict[str, dict[str, Any]] = dict(state.get("job_history") or {})
        for job in jobs:
            jid = str(job.get("job_id") or "")
            job_approval_id = job.get("approval_id") or job.get("recommendation_id")
            if jid not in ids and job_approval_id != approval_id:
                continue
            row = dict(history.get(jid) or {})
            if not row and jid:
                row = {"job_id": jid}
            row["status"] = job["status"]
            row["output_summary"] = str(job.get("progress") or row.get("output_summary") or "")[
                :800
            ]
            if jid:
                history[jid] = row
        state["job_history"] = history


def update_job_record_status(
    thread_id: str,
    job_id: str,
    status: str,
    progress: str,
) -> None:
    """Patch status/progress on the in-checkpoint job list row matching ``job_id``."""
    with _update_checkpoint(thread_id) as state:
        jobs = list(state.get("jobs") or [])
        for job in jobs:
            if job.get("job_id") == job_id:
                job["status"] = status
                job["progress"] = progress
        state["jobs"] = jobs[-30:]


def remove_job_record(thread_id: str, job_id: str) -> None:
    """Drop one job snapshot from the checkpoint job list after runtime deletion."""
    with _update_checkpoint(thread_id) as state:
        state["jobs"] = [job for job in (state.get("jobs") or []) if job.get("job_id") != job_id]


def _observer_conversation_line(
    *,
    project_id: str,
    thread_id: str,
    intent: UtteranceIntent,
    utterance_facts: dict[str, Any],
    user_message: str = "",
) -> str:
    """Generate one assistant line via the shared Conversation utterance path for observers."""
    store = get_store()
    project = store.get_project(project_id)
    briefing = build_session_briefing(project_id=project_id, thread_id=thread_id)
    inp = build_conversation_turn(
        intent=intent,
        user_message=user_message or "Status update for the user.",
        briefing=briefing,
        project_scope=project.introduction or "",
        user_fields=None,
        utterance_facts=utterance_facts,
    )
    return invoke_conversation_utterance(inp, intent=intent)


def _gist_followup_utterance(
    *,
    project_id: str,
    thread_id: str,
    job: dict[str, Any],
    worker_output: dict[str, Any],
) -> str:
    """Build a user-facing gist job completion line (saved summary or source error)."""
    source_error = str(
        worker_output.get("source_error")
        or ("fetch_failed" if worker_output.get("error") else "")
        or ""
    ).strip()
    graph_committed = bool(worker_output.get("graph_write"))
    awaiting = bool(
        worker_output.get("approval_type") == "reorg"
        and (worker_output.get("approval_id") or job.get("status") == "awaiting_approval")
    )
    facts: dict[str, Any] = {
        "worker": "gist",
        "job_id": job.get("job_id"),
        "job_status": job.get("status"),
        "gist_saved": bool(worker_output.get("gist_saved")),
        "graph_committed": graph_committed,
        "awaiting_approval": awaiting,
        "source_error": source_error or None,
    }
    return _observer_conversation_line(
        project_id=project_id,
        thread_id=thread_id,
        intent=UtteranceIntent.GIST_FOLLOWUP,
        utterance_facts=facts,
    )


def _should_worker_completion_followup(job: dict[str, Any], worker_output: dict[str, Any]) -> bool:
    """Return True when a successful background job warrants a proactive assistant follow-up."""
    if job.get("status") != "done":
        return False
    if worker_output.get("error"):
        return False
    worker = str(job.get("worker") or job.get("kind") or "")
    if worker in {"gist", "conversation", "job_control"}:
        return False
    if worker_output.get("scope_committed"):
        return True
    return bool(worker_output.get("graph_write"))


def _worker_completion_followup_utterance(
    *,
    project_id: str,
    thread_id: str,
    job: dict[str, Any],
    worker_output: dict[str, Any],
) -> str:
    """Produce completion copy for intradoc, link, scope, and other graph-writing workers."""
    worker = str(job.get("worker") or job.get("kind") or "task")
    if worker == "project_scope" and worker_output.get("scope_committed"):
        return (
            "Your project scope is saved. "
            "Share a paper or link when you want to start building the knowledge graph."
        )
    if worker == "intradoc" and worker_output.get("graph_write"):
        return (
            "The deep read finished and the intra-doc graph was committed. "
            "Revert the turn if you want to undo it."
        )
    if worker == "link" and worker_output.get("graph_write"):
        return "Link placement is on the graph now. Revert the turn if you want to undo it."
    facts: dict[str, Any] = {
        "worker": worker,
        "label": job.get("label"),
        "job_id": job.get("job_id"),
        "graph_committed": bool(worker_output.get("graph_write")),
        "scope_committed": bool(worker_output.get("scope_committed")),
    }
    line = _observer_conversation_line(
        project_id=project_id,
        thread_id=thread_id,
        intent=UtteranceIntent.PROACTIVE_COMPLETE,
        utterance_facts=facts,
    )
    if line and line != EMERGENCY_FALLBACK:
        return line
    label = str(job.get("label") or worker).strip() or "Background job"
    if facts.get("scope_committed"):
        return (
            "Project scope is saved. Share a paper, article, or link when you're ready "
            "to add your first source to the graph."
        )
    if facts.get("graph_committed"):
        return f"{label} finished—the update is on the knowledge graph."
    return f"{label} finished."


def _proactive_utterance(
    *,
    project_id: str,
    thread_id: str,
    meta: dict[str, Any],
) -> str:
    """Map workflow-agent proactive meta to a Conversation-generated script line."""
    kind = meta.get("kind")
    if kind == "review":
        intent = UtteranceIntent.PROACTIVE_REVIEW
    elif kind == "complete":
        intent = UtteranceIntent.PROACTIVE_COMPLETE
    else:
        return ""
    return _observer_conversation_line(
        project_id=project_id,
        thread_id=thread_id,
        intent=intent,
        utterance_facts=meta,
    )


def observer_ingest_job(
    *,
    project_id: str,
    thread_id: str,
    job: dict[str, Any],
    worker_output: dict[str, Any],
) -> None:
    """Merge finished job state into checkpoint, emit events, and optional assistant follow-ups."""
    jid = job.get("job_id")
    snippet = (worker_output.get("reply") or "")[:400]
    wa = run_workflow_agent(job=job, worker_output=worker_output)
    assistant_followup: str | None = None
    worker_name = str(job.get("worker") or job.get("kind") or "")
    if (
        worker_name == "gist"
        and job.get("status") in {"done", "awaiting_approval"}
        and (
            worker_output.get("source_summary")
            or worker_output.get("source_error")
            or worker_output.get("error")
        )
    ):
        assistant_followup = _gist_followup_utterance(
            project_id=project_id,
            thread_id=thread_id,
            job=job,
            worker_output=worker_output,
        )
    elif _should_worker_completion_followup(job, worker_output):
        assistant_followup = _worker_completion_followup_utterance(
            project_id=project_id,
            thread_id=thread_id,
            job=job,
            worker_output=worker_output,
        )
    with _update_checkpoint(thread_id) as state:
        jobs: list[dict[str, Any]] = list(state.get("jobs") or [])
        jobs = [j for j in jobs if j.get("job_id") != jid]
        jobs.append(dict(job))
        state["jobs"] = jobs[-30:]
        state["last_worker"] = job.get("worker") or job.get("kind")
        state["last_route"] = job.get("worker") or job.get("kind")
        if snippet:
            state["last_worker_result_snippet"] = snippet
        state["recommendation_cards"] = wa.get("recommendation_cards") or []
        state["proactive_script"] = wa.get("proactive_script") or ""
        if assistant_followup:
            state["last_worker_result_snippet"] = assistant_followup[:400]

    if job.get("status") == "done" and worker_output.get("graph_write"):
        record_recent_graph_change(
            store=get_store(),
            project_id=project_id,
            thread_id=thread_id,
            operation=str(job.get("worker") or job.get("kind") or "graph_update"),
            payload=worker_output.get("payload"),
            result=worker_output,
            turn_id=str(job.get("parent_turn_id") or job.get("turn_id") or "") or None,
        )

    publish_session_event(
        thread_id,
        {"type": "job_update", "job": job, "source": "observer"},
    )
    if assistant_followup:
        append_transcript_turn(thread_id, role="assistant", text=assistant_followup)
        publish_session_event(
            thread_id,
            {
                "type": "assistant_followup",
                "job_id": jid,
                "worker": worker_name,
                "text": assistant_followup,
            },
        )
    proactive_meta = wa.get("proactive_meta")
    should_proactive = bool(proactive_meta) and (
        (
            job.get("status") == "awaiting_approval"
            and (worker_output.get("approval_id") or job.get("approval_id"))
            and not assistant_followup
        )
        or (job.get("status") == "done" and not assistant_followup)
    )
    if should_proactive:
        proactive = _proactive_utterance(
            project_id=project_id,
            thread_id=thread_id,
            meta=proactive_meta or {},
        )
        state_proactive = proactive or ""
        with _update_checkpoint(thread_id) as state:
            state["proactive_script"] = state_proactive[:512]
        publish_session_event(
            thread_id,
            {
                "type": "proactive",
                "job_id": jid,
                "text": proactive,
                "recommendation_cards": wa.get("recommendation_cards"),
            },
        )
        publish_session_event(
            thread_id,
            {
                "type": "recommendation",
                "cards": wa.get("recommendation_cards") or [],
            },
        )


def _reorg_pending_approval_state(ctx: ToolContext) -> tuple[int, set[str]]:
    """Dock reorg HITL count and ids (scope approvals are tracked separately)."""
    approvals = dock_tools.list_pending_approvals(ctx)
    reorg_items = [
        item for item in (approvals.get("items") or []) if item.get("approval_type") == "reorg"
    ]
    pending_count = len(reorg_items)
    pending_approval_ids = {str(item.get("id")) for item in reorg_items if item.get("id")}
    return pending_count, pending_approval_ids


def _merged_thread_jobs(
    thread_id: str,
    pending_approval_ids: set[str],
) -> tuple[dict[str, dict[str, Any]], dict[str, Any]]:
    """Merge checkpoint job ledger with runtime jobs (runtime wins on duplicate ids)."""
    job_runtime.reconcile_pending_approvals(thread_id, pending_approval_ids)
    runtime_jobs = job_runtime.list_jobs(thread_id)
    ckpt = _checkpoint_for(thread_id)
    merged: dict[str, dict[str, Any]] = {}
    for j in (ckpt.get("jobs") or []) + runtime_jobs:
        jid = j.get("job_id")
        if jid:
            merged[jid] = dict(j)
    return merged, ckpt


def _briefing_pending_jobs(merged: dict[str, dict[str, Any]]) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for job in merged.values():
        if job.get("status") != "pending":
            continue
        rows.append(
            {
                "job_id": str(job.get("job_id") or ""),
                "worker": str(job.get("worker") or job.get("kind") or ""),
                "label": str(job.get("label") or "")[:160],
                "blocked_by_job_ids": [str(x) for x in (job.get("blocked_by_job_ids") or []) if x],
                "edit_revision": int(job.get("edit_revision") or 0),
            }
        )
    return rows


def _briefing_open_jobs(
    merged: dict[str, dict[str, Any]],
    pending_approval_ids: set[str],
) -> list[dict[str, Any]]:
    return [
        job
        for job in merged.values()
        if job.get("status") in {"running", "paused", "awaiting_approval"}
        and (
            job.get("status") != "awaiting_approval"
            or (job.get("approval_id") or job.get("recommendation_id")) in pending_approval_ids
        )
    ]


def _briefing_active_jobs(open_jobs: list[dict[str, Any]]) -> list[dict[str, str]]:
    return [
        {
            key: str(job.get(key) or "")
            for key in ("job_id", "worker", "status", "label")
            if job.get(key) is not None
        }
        for job in open_jobs
    ][:5]


def _briefing_completed_worker_results(
    merged: dict[str, dict[str, Any]],
) -> list[dict[str, str]]:
    completed: list[dict[str, str]] = []
    for job in reversed(list(merged.values())):
        if job.get("status") not in {"done", "awaiting_approval"}:
            continue
        output = job.get("output") or {}
        result = str(output.get("source_summary") or output.get("summary") or "").strip()
        if not result:
            continue
        completed.append(
            {
                "job_id": str(job.get("job_id") or ""),
                "worker": str(job.get("worker") or job.get("kind") or ""),
                "status": str(job.get("status") or "done"),
                "label": str(job.get("label") or "")[:160],
                "source_title": str(output.get("source_title") or "")[:200],
                "source_url": str(output.get("source_url") or "")[:500],
                "result": result[:800],
            }
        )
        if len(completed) == 2:
            break
    return list(reversed(completed))


def _briefing_recent_jobs(
    thread_id: str,
    *,
    scope_complete: bool,
    pending_reorg_count: int,
) -> list[dict[str, str]]:
    history_rows = list(reversed(list_job_history(thread_id)))[:15]
    recent_jobs: list[dict[str, str]] = []
    for row in history_rows:
        item = {
            key: str(row.get(key) or "")
            for key in (
                "job_id",
                "worker",
                "status",
                "label",
                "source_url",
                "source_title",
                "output_summary",
            )
            if row.get(key) is not None
        }
        if (
            scope_complete
            and item.get("worker") == "project_scope"
            and item.get("status") == "awaiting_approval"
            and pending_reorg_count == 0
        ):
            item["status"] = "done"
            item["output_summary"] = item.get("output_summary") or "Project scope approved."
        recent_jobs.append(item)
    return recent_jobs


def build_session_briefing(
    *,
    project_id: str,
    thread_id: str,
    include_worker_result: bool = False,
) -> SessionBriefing:
    """Assemble dock/Supervisor briefing: scope phase, jobs, approvals, and recent results."""
    store = get_store()
    project = store.get_project(project_id)
    ctx = ToolContext(project_id=project_id, thread_id=thread_id, store=store)
    pending_count, pending_approval_ids = _reorg_pending_approval_state(ctx)
    merged, ckpt = _merged_thread_jobs(thread_id, pending_approval_ids)
    open_jobs = _briefing_open_jobs(merged, pending_approval_ids)
    scope = (project.introduction or "")[:500]
    complete = project_scope_complete(project.introduction)
    worker_snippet = ""
    if include_worker_result or complete:
        worker_snippet = str(ckpt.get("last_worker_result_snippet") or "")[:400]

    briefing: SessionBriefing = {
        "project_scope_snippet": scope,
        "scope_complete": complete,
        "dock_phase": "research" if complete else "scope_onboarding",
        "active_jobs": _briefing_active_jobs(open_jobs),
        "pending_jobs": _briefing_pending_jobs(merged)[:10],
        "recent_jobs": _briefing_recent_jobs(
            thread_id,
            scope_complete=complete,
            pending_reorg_count=pending_count,
        ),
        "active_job_affinity": sorted(
            {str(job.get("affinity_key")) for job in open_jobs if job.get("affinity_key")}
        )[-3:],
        "last_route": str(ckpt.get("last_route") or ""),
        "pending_approval_count": pending_count,
        "scope_committed": complete,
        "completed_worker_results": _briefing_completed_worker_results(merged),
        "worker_result_snippet": worker_snippet,
        "recommendation_cards": list(ckpt.get("recommendation_cards") or []),
        "proactive_script": str(ckpt.get("proactive_script") or ""),
    }
    return briefing


def upsert_job_history(thread_id: str, job: dict[str, Any]) -> None:
    """Append-only job run ledger for history UI and status answers."""
    jid = job.get("job_id")
    if not jid:
        return
    output = job.get("output") or {}
    summary = str(
        output.get("source_summary")
        or output.get("summary")
        or output.get("reply")
        or job.get("progress")
        or ""
    ).strip()[:800]
    row = {
        "job_id": str(jid),
        "parent_turn_id": str(job.get("parent_turn_id") or ""),
        "worker": str(job.get("worker") or job.get("kind") or ""),
        "status": str(job.get("status") or "running"),
        "label": str(job.get("label") or "")[:160],
        "source_url": str(output.get("source_url") or "")[:500],
        "source_title": str(output.get("source_title") or "")[:200],
        "output_summary": summary,
        "approval_id": str(job.get("approval_id") or job.get("recommendation_id") or ""),
        "blocked_by_job_ids": [str(x) for x in (job.get("blocked_by_job_ids") or []) if x],
        "updated_at": time.time(),
        "reverted_at": job.get("reverted_at"),
    }
    with _update_checkpoint(thread_id) as state:
        history: dict[str, dict[str, Any]] = dict(state.get("job_history") or {})
        prev = history.get(str(jid)) or {}
        if prev.get("created_at"):
            row["created_at"] = prev["created_at"]
        else:
            row["created_at"] = time.time()
        history[str(jid)] = {**prev, **row}
        state["job_history"] = history


def mark_job_history_reverted(thread_id: str, job_id: str) -> None:
    """Tag a job history row as superseded when the user reverts its parent turn."""
    with _update_checkpoint(thread_id) as state:
        history: dict[str, dict[str, Any]] = dict(state.get("job_history") or {})
        row = history.get(job_id)
        if not row:
            return
        row["reverted_at"] = time.time()
        row["status"] = "superseded_by_revert"
        history[job_id] = row
        state["job_history"] = history


def list_job_history(thread_id: str) -> list[dict[str, Any]]:
    """Return job history rows sorted by most recently updated."""
    ckpt = _checkpoint_for(thread_id)
    history = ckpt.get("job_history") or {}
    items = list(history.values())
    items.sort(key=lambda r: float(r.get("updated_at") or r.get("created_at") or 0))
    return items
