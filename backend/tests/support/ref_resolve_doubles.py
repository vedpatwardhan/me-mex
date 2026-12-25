"""Deterministic structurer / rerank stubs for graph reference resolution unit tests."""

from __future__ import annotations

from app.llm.schemas import ReferenceMention, ReferenceResolutionResult


def structure_with_title_bind_minus_one(title: str):
    def _fake(utterance, menu, *, routing_hints, ledger_by_name):
        if title in (utterance or ""):
            return ReferenceResolutionResult(
                references=[
                    ReferenceMention(mention=title, proxy=-1, kind="name"),
                ]
            )
        return ReferenceResolutionResult(references=[])

    return _fake


def rerank_bind_title_to_id(title: str, node_id: str):
    def _fake(store, project_id, name, seed_ids, *, genesis_id):
        if (name or "").strip() == title:
            return node_id
        return None

    return _fake
