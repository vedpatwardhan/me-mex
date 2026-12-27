"""Project-scope LLM inputs and post-LLM revision policy (committed intro is the baseline)."""

from __future__ import annotations

import json
from typing import Any

from app.db import ToolContext
from app.llm.schemas import ProjectScopeResult


def _truthy_flag(value: Any) -> bool:
    return value is True or str(value or "").lower() in ("1", "true", "yes")


def scope_force_rewrite_from_context(context: dict[str, Any] | None) -> bool:
    """Read materialized ``scope_force_rewrite`` or legacy custom_fields flags."""
    decision = (context or {}).get("supervisor_decision") or {}
    if decision.get("scope_force_rewrite") is True:
        return True
    fields = (context or {}).get("custom_fields") or {}
    planning = (context or {}).get("planning_contract") or {}
    if _truthy_flag(fields.get("force_scope_rewrite")):
        return True
    if _truthy_flag(fields.get("force_project_scope")):
        return True
    return bool(planning.get("force_project_scope"))


def build_project_scope_llm_payload(
    ctx: ToolContext,
    text: str,
    *,
    context: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Inputs for the ProjectScope chain."""
    context = context or {}
    proj = ctx.store.get_project(ctx.project_id)
    committed = (proj.introduction or "").strip()
    baseline = committed
    decision = context.get("supervisor_decision") or {}
    supervisor_candidate = str(decision.get("content") or "").strip()
    force_replace = scope_force_rewrite_from_context(context)

    return {
        "committed_scope": committed,
        "baseline_proposal": baseline,
        "supervisor_candidate": supervisor_candidate,
        "current_scope": committed,
        "latest_user_message": text,
        "force_scope_rewrite": force_replace,
    }


def project_scope_payload_json(
    ctx: ToolContext,
    text: str,
    *,
    context: dict[str, Any] | None = None,
) -> str:
    return json.dumps(
        build_project_scope_llm_payload(ctx, text, context=context),
        ensure_ascii=False,
    )


def finalize_scope_result(
    result: ProjectScopeResult,
    payload: dict[str, Any],
) -> ProjectScopeResult:
    """Apply revision-mode policy after structured ProjectScope output."""
    if payload.get("force_scope_rewrite") or not payload.get("baseline_proposal"):
        return result.model_copy(update={"revision_mode": "replace"})
    return result
