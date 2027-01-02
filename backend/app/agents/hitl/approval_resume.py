"""HITL approval resume for dock reorg (only remaining confirm gate)."""

from __future__ import annotations

import logging

from app.agents.jobs import job_runtime
from app.db import ToolContext
from app.errors import NotFoundError

_log = logging.getLogger("memex.v2.approval_resume")

_REMOVED_APPROVAL_TYPES = frozenset({"link", "intradoc", "gist", "project_scope"})


def resume_approval(
    *,
    store,
    project_id: str,
    thread_id: str,
    approval_id: str,
    action: str,
    context_json: dict | None = None,
) -> dict:
    """Resolve a pending **reorg** approval and apply split when guidance is present.

    Called from ``POST /api/agent/resume`` (reorg-only) and legacy resume paths.
    Other approval types auto-commit in workers; dismiss still clears any pending row.
    """
    from app.services.hitl_traces import append_hitl_label_trace, log_hitl_action

    pending = store._db.pending_approvals.find_one({"_id": approval_id})
    if not pending:
        raise NotFoundError(approval_id)
    approval_type = pending.get("approval_type") or ""

    if action == "approve" and approval_type not in ("reorg", "placement"):
        if approval_type in _REMOVED_APPROVAL_TYPES:
            raise ValueError(
                f"{approval_type} dock approvals are removed; changes commit in the worker job. "
                "Only reorg layout confirm uses resume_approval."
            )
        raise ValueError(f"Unsupported approval_type for resume: {approval_type}")

    ctx = ToolContext(project_id=project_id, thread_id=thread_id, store=store)
    item = store.resolve_approval(approval_id, action)
    log_hitl_action(
        action=action,
        approval_id=approval_id,
        thread_id=thread_id,
        project_id=project_id,
        approval_type=item.approval_type,
    )

    if action != "approve":
        job_runtime.resolve_approval_job(thread_id, approval_id, action)
        return {
            "status": "dismissed",
            "approval_id": approval_id,
            "approval_type": item.approval_type,
            "graph_write": False,
            "reply": _approval_reply(item.approval_type, item.title, {}, action="dismiss"),
        }

    if approval_type == "placement":
        from app.agents.jobs.artifact_commit import apply_placement

        payload = dict(item.payload or {})
        turn_id = (context_json or {}).get("turn_id")
        result = apply_placement(
            ctx,
            payload=payload,
            thread_id=thread_id,
            turn_id=str(turn_id) if turn_id else None,
        )
        job_runtime.resolve_approval_job(thread_id, approval_id, "approve")
        graph_write = bool(result.get("graph_write"))
        return {
            "status": "approved",
            "approval_id": approval_id,
            "approval_type": "placement",
            "graph_write": graph_write,
            "reply": result.get("reply") or _approval_reply("placement", item.title, result),
        }

    from app.agents.reorg.commit import commit_reorg_split
    from app.agents.turn.context import dispatch_user_text

    append_hitl_label_trace(ctx, item)
    guidance = dispatch_user_text(context_json or {})
    if not guidance:
        return {
            "status": "approved",
            "approval_id": approval_id,
            "approval_type": "reorg",
            "graph_write": False,
            "reply": "Add how to split this hub in your next message (approve_reorg with guidance).",
        }
    result = commit_reorg_split(
        ctx,
        approval_id=approval_id,
        user_guidance=guidance,
        resolve_approval=False,
    )
    if result.get("error"):
        result.setdefault("status", "approved")
        result.setdefault("approval_id", approval_id)
        result.setdefault("approval_type", "reorg")
        result.setdefault("graph_write", False)
        return result
    return _resolved_reorg(
        store=store,
        project_id=project_id,
        thread_id=thread_id,
        approval_id=approval_id,
        title=item.title,
        payload=item.payload or {},
        result=result,
    )


def _resolved_reorg(
    *,
    store,
    project_id: str,
    thread_id: str,
    approval_id: str,
    title: str,
    payload: dict,
    result: dict,
) -> dict:
    job_runtime.resolve_approval_job(thread_id, approval_id, "approve")
    from app.agents.session.session_plane import record_recent_graph_change

    record_recent_graph_change(
        store=store,
        project_id=project_id,
        thread_id=thread_id,
        operation="reorg",
        payload=payload,
        result=result,
    )
    result.setdefault("status", "approved")
    result.setdefault("approval_id", approval_id)
    result.setdefault("approval_type", "reorg")
    result.setdefault("graph_write", True)
    result["reply"] = result.get("reply") or _approval_reply("reorg", title, result)
    return result


def finalize_reorg_commit_result(
    *,
    store,
    project_id: str,
    thread_id: str,
    approval_id: str,
    result: dict,
    context_json: dict | None = None,
) -> dict:
    """Close job ledger and session journal after a successful reorg split from the worker."""
    item_doc = store._db.pending_approvals.find_one({"_id": approval_id}) or {}
    return _resolved_reorg(
        store=store,
        project_id=project_id,
        thread_id=thread_id,
        approval_id=approval_id,
        title=str(item_doc.get("title") or "reorg"),
        payload=dict(item_doc.get("payload") or {}),
        result=result,
    )


def _approval_reply(
    approval_type: str,
    title: str,
    result: dict,
    *,
    action: str = "approve",
) -> str:
    """Generate natural acknowledgement for reorg approval dismiss/approve."""
    from app.agents.turn.conversation_utterance import (
        EMERGENCY_FALLBACK,
        UtteranceIntent,
        build_conversation_llm_input,
        invoke_conversation_utterance,
    )

    inp = build_conversation_llm_input(
        intent=UtteranceIntent.APPROVAL_ACK,
        user_message=f"The user {action}d a pending change.",
        briefing={},
        project_scope="",
        utterance_facts={
            "approval_type": approval_type,
            "title": title,
            "action": action,
            "result": {k: v for k, v in result.items() if k in {"status", "graph_write"}},
        },
    )
    try:
        reply = invoke_conversation_utterance(inp, intent=UtteranceIntent.APPROVAL_ACK)
        if reply and reply.casefold().strip(".! ") not in {"approved", "done", "success"}:
            return reply
    except Exception:  # noqa: BLE001 - graph write has completed; retain a natural fallback
        _log.exception("Approval acknowledgement generation failed for %s", approval_type)
    return EMERGENCY_FALLBACK
