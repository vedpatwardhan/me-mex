"""Apply hub split after dock approve + user partition guidance."""

from __future__ import annotations

import logging

from app.agents.reorg.partition import build_split_command_for_hub
from app.db import ToolContext
from app.graph.reorg_apply import apply_split_concept

_log = logging.getLogger("memex.reorg.commit")


def _hub_id_from_approval_payload(payload: dict) -> str | None:
    before = payload.get("before") or {}
    hub_id = before.get("hub_id") or payload.get("hub_id")
    if hub_id:
        return str(hub_id)
    prop_before = payload.get("before")
    if isinstance(prop_before, dict) and prop_before.get("hub_id"):
        return str(prop_before["hub_id"])
    return None


def commit_reorg_split(
    ctx: ToolContext,
    *,
    approval_id: str,
    user_guidance: str,
    resolve_approval: bool = True,
) -> dict:
    """Partition with user text, apply split, optionally close pending approval."""
    pending = ctx.store._db.pending_approvals.find_one({"_id": approval_id})
    if not pending:
        return {
            "reply": "That reorg preview was not found.",
            "graph_write": False,
            "error": True,
        }
    status = pending.get("status")
    if status not in ("pending", "approved"):
        return {
            "reply": "That reorg preview is no longer open.",
            "graph_write": False,
            "error": True,
        }
    if pending.get("approval_type") != "reorg":
        return {
            "reply": "That approval is not a reorg preview.",
            "graph_write": False,
            "error": True,
        }

    payload = pending.get("payload") or {}
    hub_id = _hub_id_from_approval_payload(payload)
    if not hub_id and payload.get("proposal_id"):
        doc = ctx.store._db.reorg_proposals.find_one({"_id": payload["proposal_id"]})
        if doc:
            hub_id = (doc.get("before") or {}).get("hub_id")

    if not hub_id:
        return {
            "reply": "Reorg approval is missing hub context.",
            "graph_write": False,
            "error": True,
        }

    guidance = (user_guidance or "").strip()
    if not guidance:
        return {
            "reply": "Tell me how to group this hub's neighbors before I split it.",
            "graph_write": False,
            "error": True,
        }

    split_command = build_split_command_for_hub(ctx, hub_id, guidance)
    if not split_command:
        return {
            "reply": "Partition could not be validated for that hub — try different grouping guidance.",
            "graph_write": False,
            "error": True,
        }

    result = apply_split_concept(ctx, split_command)
    result.setdefault("hub_id", hub_id)
    result.setdefault("proposal_id", payload.get("proposal_id"))

    if resolve_approval and status == "pending":
        ctx.store.resolve_approval(approval_id, "approve")

    return result
