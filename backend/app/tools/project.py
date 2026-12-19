"""Deterministic project workspace mutations."""

from __future__ import annotations

from app.db import ToolContext
from app.services.timing import timed_tool


@timed_tool
def update_project_scope(ctx: ToolContext, *, introduction: str) -> dict:
    """Update project introduction and sync the genesis hub description."""
    ctx.store.update_project_scope(ctx.project_id, introduction)
    return {"project_id": ctx.project_id, "introduction": introduction}
