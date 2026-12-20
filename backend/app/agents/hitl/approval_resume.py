"""HITL approval resume for dock reorg and auto-commit approval types."""

from __future__ import annotations

import logging

from app.agents.jobs import job_runtime
from app.db import ToolContext

_log = logging.getLogger("memex.v2.approval_resume")


def resume_approval(
    *,
    store,
    project_id: str,
    thread_id: str,
    approval_id: str,
    action: str,
    context_json: dict | None = None,
) -> dict:
    """Resolve a dock approval (placement, intradoc, reorg, gist, scope) and update jobs.

    Args:
        store: Persistence store.
        project_id: Active project id.
        thread_id: Conversation thread id.
        approval_id: Pending approval row id.
        action: ``approve`` or dismiss-style action strings.
        context_json: Optional turn context (e.g. ``turn_id`` for journal effects).

    Returns:
        Result dict with status, reply, and graph_write flags for the client.
    """
    from app.services.hitl_traces import append_hitl_label_trace, log_hitl_action
    from app.tools import reorg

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

    def _resolved(result: dict) -> dict:
        """Finalize runtime job state and enrich approval result metadata."""
        job_runtime.resolve_approval_job(thread_id, approval_id, action)
        from app.agents.session.session_plane import record_recent_graph_change

        record_recent_graph_change(
            store=store,
            project_id=project_id,
            thread_id=thread_id,
            operation=item.approval_type,
            payload=item.payload,
            result=result,
        )
        result.setdefault("status", "approved")
        result.setdefault("approval_id", approval_id)
        result.setdefault("approval_type", item.approval_type)
        result.setdefault("graph_write", True)
        result["reply"] = result.get("reply") or _approval_reply(
            item.approval_type,
            item.title,
            result,
        )
        return result

    from app.agents.jobs import artifact_commit

    payload = item.payload
    turn_id = (context_json or {}).get("turn_id")
    if item.approval_type == "placement":
        targets = [c[0] for c in payload.get("candidates", [])[:2]]
        append_hitl_label_trace(ctx, item, chosen_ids=targets)
        result = artifact_commit.apply_placement(
            ctx,
            payload=payload,
            thread_id=thread_id,
            turn_id=turn_id,
        )
        return _resolved(result)
    if item.approval_type == "intra_doc_staging":
        result = artifact_commit.apply_intra_doc_staging(
            ctx,
            payload=payload,
            context_json=context_json,
            thread_id=thread_id,
            turn_id=turn_id,
        )
        return _resolved(result)
    if item.approval_type == "reorg":
        append_hitl_label_trace(ctx, item)
        return _resolved(reorg.apply_reorg_plan(ctx, proposal_id=payload["proposal_id"]))
    if item.approval_type == "gist_root":
        return _resolved(
            artifact_commit.apply_gist_root(
                ctx,
                payload=payload,
                thread_id=thread_id,
                turn_id=turn_id,
            )
        )
    if item.approval_type == "project_scope":
        intro = payload.get("proposed_introduction") or payload.get("introduction") or ""
        result = artifact_commit.apply_project_scope(
            store=store,
            project_id=project_id,
            thread_id=thread_id,
            introduction=str(intro),
            turn_id=turn_id,
        )
        job_runtime.resolve_approval_job(thread_id, approval_id, action)
        return {
            **result,
            "status": "approved",
            "approval_id": approval_id,
            "approval_type": item.approval_type,
            "reply": _scope_approval_reply(str(intro)),
        }
    return _resolved({"status": "approved", "approval_id": approval_id})


def _scope_approval_reply(introduction: str) -> str:
    """Generate natural acknowledgement after project scope approval."""
    from app.agents.turn.conversation_utterance import (
        EMERGENCY_FALLBACK,
        SCOPE_APPROVAL_EMERGENCY,
        UtteranceIntent,
        build_conversation_turn,
        invoke_conversation_utterance,
    )

    inp = build_conversation_turn(
        intent=UtteranceIntent.APPROVAL_ACK,
        user_message="The user approved the project scope.",
        briefing={},
        project_scope=introduction,
        utterance_facts={"approval_type": "project_scope", "action": "approve"},
    )
    try:
        text = invoke_conversation_utterance(inp, intent=UtteranceIntent.APPROVAL_ACK)
        if text and text != EMERGENCY_FALLBACK and "scope" in text.lower():
            return text
    except Exception:  # noqa: BLE001 - scope is committed before optional acknowledgement generation
        _log.exception("Scope approval acknowledgement generation failed")
    return SCOPE_APPROVAL_EMERGENCY


def _approval_reply(
    approval_type: str,
    title: str,
    result: dict,
    *,
    action: str = "approve",
) -> str:
    """Generate natural acknowledgement for a generic graph approval dismiss/approve."""
    from app.agents.turn.conversation_utterance import (
        EMERGENCY_FALLBACK,
        UtteranceIntent,
        build_conversation_turn,
        invoke_conversation_utterance,
    )

    inp = build_conversation_turn(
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
