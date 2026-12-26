"""Project scope worker — introduction drafting and commit."""

from __future__ import annotations

import json

from app.agents.workers._support import _job_checkpoint
from app.db import ToolContext
from app.llm import get_chains


def project_scope_worker(ctx: ToolContext, text: str, context: dict | None = None) -> dict:
    """Draft and commit project introduction/scope via ``get_chains().project_scope``.

    Builds payload from ``project_scope_payload_json``, normalizes LLM output, stores a scope
    proposal on the thread, and persists introduction through ``apply_project_scope``.

    Args:
        ctx: Tool execution context.
        text: User utterance describing desired scope.
        context: Optional turn context for checkpoints and turn journal ids.

    Returns:
        Worker output with ``scope_committed`` and proposal preview on success.
    """
    from app.agents.hitl.scope_proposal import (
        normalize_scope_result,
        project_scope_payload_json,
        update_scope_proposal,
    )
    from app.agents.jobs.artifact_commit import apply_project_scope

    context = context or {}
    _job_checkpoint(context)
    payload = json.loads(project_scope_payload_json(ctx, text, context=context))
    _job_checkpoint(context)
    raw_result = get_chains().project_scope.invoke(
        {"payload": json.dumps(payload, ensure_ascii=False)}
    )
    _job_checkpoint(context)
    try:
        result = normalize_scope_result(raw_result, payload)
    except (TypeError, ValueError) as exc:
        return {"reply": str(exc), "graph_write": False, "error": True}
    proposed = result.proposed_introduction.strip()
    if not proposed:
        return {
            "reply": "I couldn't prepare a scope update yet. Please clarify what the project covers.",
            "graph_write": False,
        }

    update_scope_proposal(ctx.thread_id, proposed)
    _job_checkpoint(context)
    committed = apply_project_scope(
        store=ctx.store,
        project_id=ctx.project_id,
        thread_id=ctx.thread_id,
        introduction=proposed,
        turn_id=context.get("turn_id"),
    )
    return {
        "reply": committed.get("reply", "Project scope updated."),
        "scope_revision_mode": result.revision_mode,
        "scope_committed": True,
        "graph_write": True,
        "proposal_preview": proposed[:400],
        "progress": committed.get("reply"),
    }
