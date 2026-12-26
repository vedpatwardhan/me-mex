"""Headless worker handlers — LLM via `get_chains().*.invoke()` only."""

from __future__ import annotations

from app.agents.routing.supervisor_invoke import invoke_supervisor_route
from app.agents.workers._support import _scorer_node
from app.agents.workers.conversation import conversation_worker
from app.agents.workers.gist import _summarize_source, gist_worker
from app.agents.workers.intradoc import intradoc_worker
from app.agents.workers.job_control import job_control_worker
from app.agents.workers.link import link_place_worker
from app.agents.workers.project_scope import project_scope_worker
from app.agents.workers.reorg import reorg_recommend_worker, reorg_worker
from app.agents.workers.retrieval import retrieval_worker
from app.agents.workers.route import (
    reconcile_supervisor_plan,
    reconcile_supervisor_source_fields,
    route_intent,
)
from app.config import settings
from app.llm.budget import passage_chunk_size_chars

__all__ = [
    "_scorer_node",
    "_summarize_source",
    "conversation_worker",
    "gist_worker",
    "intradoc_worker",
    "invoke_supervisor_route",
    "job_control_worker",
    "link_place_worker",
    "passage_chunk_size_chars",
    "project_scope_worker",
    "reconcile_supervisor_plan",
    "reconcile_supervisor_source_fields",
    "reorg_recommend_worker",
    "reorg_worker",
    "retrieval_worker",
    "route_intent",
    "settings",
]
