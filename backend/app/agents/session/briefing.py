"""Session briefing types (04 §12.11)."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, TypedDict

CONVERSATION_BRIEFING_KEYS: tuple[str, ...] = (
    "project_scope_snippet",
    "scope_complete",
    "dock_phase",
    "completed_worker_results",
    "active_jobs",
    "recent_jobs",
    "pending_jobs",
    "pending_approval_count",
)


def conversation_briefing_payload(briefing: Mapping[str, Any]) -> dict[str, Any]:
    """Subset of session briefing injected into Conversation LLM user messages."""
    out: dict[str, Any] = {}
    for key in CONVERSATION_BRIEFING_KEYS:
        val = briefing.get(key)
        if val in (None, [], ""):
            continue
        out[key] = val
    return out


class ActiveJobBrief(TypedDict, total=False):
    job_id: str
    kind: str
    status: str
    label: str
    worker: str


class RecommendationCard(TypedDict, total=False):
    id: str
    title: str
    rank: int
    className: str


class PendingJobBrief(TypedDict, total=False):
    job_id: str
    worker: str
    label: str
    blocked_by_job_ids: list[str]
    edit_revision: int


class SessionBriefing(TypedDict, total=False):
    project_scope_snippet: str
    scope_complete: bool
    dock_phase: str
    active_jobs: list[ActiveJobBrief]
    pending_jobs: list[PendingJobBrief]
    recent_jobs: list[dict[str, str]]
    active_job_affinity: list[str]
    last_route: str
    pending_approval_count: int
    scope_committed: bool
    completed_worker_results: list[dict[str, str]]
    worker_result_snippet: str
    recommendation_cards: list[RecommendationCard]
    proactive_script: str
