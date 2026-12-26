"""Mirror of backend/app/services/scoring_text.py for Colab gateway."""

from __future__ import annotations

from typing import Any

MAX_BODY_CHARS = 512


def format_scorer_document(node: dict[str, Any]) -> str:
    kind = str(node.get("node_kind") or "").strip()
    title = str(node.get("title") or node.get("id") or "").strip()
    body = str(node.get("description") or node.get("body") or "").strip()
    if len(body) > MAX_BODY_CHARS:
        body = body[: MAX_BODY_CHARS - 1] + "…"
    lines = [f"[{kind}] {title}" if kind else title]
    if body:
        lines.append(body)
    return "\n".join(lines)


def scorer_node_to_dict(
    *,
    id: str,
    title: str,
    node_kind: str,
    description: str = "",
) -> dict[str, Any]:
    return {
        "id": id,
        "title": title,
        "node_kind": node_kind,
        "description": description,
    }


def logits_to_relevance_probs(ids: list[str], logits: list[float]) -> dict[str, float]:
    import math

    if not ids:
        return {}
    m = max(logits)
    exps = [math.exp(x - m) for x in logits]
    total = sum(exps)
    if total <= 0:
        u = 1.0 / len(ids)
        return dict.fromkeys(ids, u)
    return {nid: e / total for nid, e in zip(ids, exps, strict=True)}
