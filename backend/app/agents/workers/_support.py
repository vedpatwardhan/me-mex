"""Shared helpers for headless worker handlers."""

from __future__ import annotations

import hashlib
from typing import Any

from app.agents.routing.routing_payload import build_structure_session_context
from app.db import Store
from app.ingest.document_structure import resolve_document_structure
from app.llm import get_chains
from app.services.decision_scorer import ScorerNode


def _job_checkpoint(context: dict[str, Any] | None) -> None:
    """Invoke the cooperative job checkpoint hook embedded in worker context, if any."""
    checkpoint = ((context or {}).get("_job_control") or {}).get("checkpoint")
    if callable(checkpoint):
        checkpoint()


def _scorer_node(store: Store, node_id: str) -> ScorerNode:
    """Build a decision-scorer query/frontier node from a graph node id."""
    node = store.get_node(node_id)
    return ScorerNode(
        id=node.id,
        title=node.title,
        node_kind=node.node_kind.value,
        description=node.description or "",
    )


def _document_title(text: str) -> str:
    """Extract a title from the first markdown heading line, if present."""
    for line in text.splitlines():
        stripped = line.strip()
        if stripped.startswith("#"):
            return stripped.lstrip("# ").strip()
    return ""


def _content_hash_for_text(text: str) -> str:
    """Return a short stable hash key for deduplicating structure resolution on inline text."""
    return hashlib.sha256(text.strip().encode("utf-8")).hexdigest()[:16]


def _resolve_structure_for_text(
    text: str,
    content_hash: str,
    *,
    purpose: str,
    worker_context: dict,
    utterance: str,
    project_id: str,
    thread_id: str,
    checkpoint=None,
):
    """Resolve section structure for gist or intradoc via ``get_chains().document_structure``.

    Args:
        text: Full normalized document body.
        content_hash: Cache key for structure reuse.
        purpose: ``gist`` or ``intradoc`` (controls section inclusion flags).
        worker_context: Turn context for session-aware structure prompting.
        utterance: Current user message.
        project_id: Active project id.
        thread_id: Conversation thread id.
        checkpoint: Optional callable invoked during long structure LLM calls.

    Returns:
        Tuple of ``(DocumentStructure, timing_ms)`` from ``resolve_document_structure``.
    """
    session_context = build_structure_session_context(
        worker_context,
        current_utterance=utterance,
        project_id=project_id,
        thread_id=thread_id,
    )
    return resolve_document_structure(
        text,
        content_hash,
        purpose=purpose,  # type: ignore[arg-type]
        session_context=session_context,
        chain_invoke=lambda payload: get_chains().document_structure.invoke(payload),
        checkpoint=checkpoint,
    )
