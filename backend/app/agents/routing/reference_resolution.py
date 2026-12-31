"""Reference resolution v2: menu, LLM structurer, mention-query scorer BFS bind."""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass, field
from typing import Any

from langchain_core.prompts import ChatPromptTemplate

from app.agents.routing.context_preprocessor import graph_candidate_row
from app.agents.session.session_plane import load_ref_bindings_by_name, load_ref_node_ids
from app.config import settings
from app.db import Store
from app.errors import NotFoundError
from app.llm.runnables import structured_llm
from app.llm.schemas import ReferenceMention, ReferenceResolutionResult
from app.prompts import load_prompt
from app.services.decision_scorer import ScorerNode, get_decision_scorer

_log = logging.getLogger("memex.v2.reference_resolution")

NO_MATCH_PROXY = -1


@dataclass
class ResolutionMenuRow:
    proxy: int
    node_id: str
    title: str
    node_kind: str
    source_uri: str = ""
    tags: list[str] = field(default_factory=list)


def collect_authoritative_ids(
    *,
    store: Store,
    project_id: str,
    selected_node_ids: list[str],
    thread_id: str,
) -> tuple[list[str], dict[str, str]]:
    """Seed ids for the proxy menu: UI pins ∪ transcript-window ref ledger.

    Does **not** add ``focus_root``, ``current_source.root_id``, or dock field ids —
    those influence menu **tags** via ``routing_hints`` only. Genesis is a ``symbols``
    entry on ``resolved_refs``, not an authoritative seed unless pinned or in ledger.

    Args:
        selected_node_ids: Canvas / dock pins for this turn (already normalized).
        thread_id: Dock conversation id; loads ref ledger from that thread's checkpoint.

    Returns:
        ``(ordered_node_ids, ledger_by_name)`` for menu build + structurer context.
    """
    ui = [str(x) for x in selected_node_ids if x]
    session_ids = load_ref_node_ids(thread_id) if thread_id else []
    ids: list[str] = []
    seen: set[str] = set()
    for nid in [*ui, *session_ids]:
        sid = str(nid or "").strip()
        if not sid or sid in seen:
            continue
        try:
            node = store.get_node(sid)
        except NotFoundError:
            continue
        if node.project_id != project_id:
            continue
        seen.add(sid)
        ids.append(sid)
    ledger_by_name = load_ref_bindings_by_name(thread_id) if thread_id else {}
    return ids, ledger_by_name


def resolution_candidate_rows(
    store: Store,
    project_id: str,
    node_ids: list[str],
) -> dict[str, dict[str, str]]:
    """Store-backed id → supervisor-style candidate row."""
    out: dict[str, dict[str, str]] = {}
    for raw in node_ids:
        nid = str(raw or "").strip()
        if not nid or nid in out:
            continue
        try:
            node = store.get_node(nid)
        except NotFoundError:
            continue
        if node.project_id != project_id:
            continue
        out[nid] = graph_candidate_row(node)
    return out


def build_resolution_menu(
    store: Store,
    project_id: str,
    authoritative_ids: list[str],
    routing_hints: dict[str, Any],
    *,
    genesis_id: str | None = None,
) -> list[ResolutionMenuRow]:
    """Build closed candidate list for the structurer LLM (proxies 1..N).

    Each row is an authoritative node id with title/kind; ``tags`` (genesis, focus,
    current_source) come from ``routing_hints`` so the model can pick deixis targets
    without expanding the id set beyond ``authoritative_ids`` (+ genesis when missing).

    Does **not** write the session ledger; read-only store lookups for display fields.
    """
    cap = settings.RESOLUTION_MENU_CAP
    # Stable order, no duplicate ids (pins first, then ledger ids from collect_authoritative_ids).
    ordered_ids = list(dict.fromkeys(authoritative_ids))
    # Genesis is a project symbol; ensure it appears on the menu even if not pinned / in ledger.
    if genesis_id and genesis_id not in ordered_ids:
        ordered_ids.append(genesis_id)

    # Tags mark a few *session routing roles* on menu slots that already came from
    # pins/ledger (current in-flight source, latest ROOT in graph history, Genesis).
    # They are not general "what this node means in the conversation" labels; that
    # context lives in routing_hints (recent_turns, ledger names, graph changes).
    hints = routing_hints or {}
    current = hints.get("current_source") or {}
    focus = hints.get("focus_root") or {}
    current_root = str(current.get("root_id") or "").strip()
    current_url = str(current.get("source_url") or "").strip()
    focus_id = str(focus.get("id") or "").strip()

    menu: list[ResolutionMenuRow] = []
    for nid in ordered_ids[:cap]:
        try:
            node = store.get_node(nid)
        except NotFoundError:
            continue
        if node.project_id != project_id:
            continue
        # Optional role tags on this proxy only; most menu slots have no tag (title/kind only).
        tags: list[str] = []
        if genesis_id and nid == genesis_id:
            tags.append("genesis")
        if focus_id and nid == focus_id:
            tags.append("focus")
        if current_root and nid == current_root or current_url and node.source_uri == current_url:
            tags.append("current_source")
        # ``proxy`` is 1-based index in this list; structurer outputs that integer (or -1).
        menu.append(
            ResolutionMenuRow(
                proxy=len(menu) + 1,
                node_id=node.id,
                title=node.title[:180],
                node_kind=node.node_kind.value,
                source_uri=node.source_uri or "",
                tags=tags,
            )
        )
    return menu


def proxy_to_node_id(menu: list[ResolutionMenuRow], proxy: int) -> str | None:
    if proxy == NO_MATCH_PROXY:
        return None
    for row in menu:
        if row.proxy == proxy:
            return row.node_id
    return None


def _menu_payload(menu: list[ResolutionMenuRow]) -> list[dict[str, Any]]:
    return [
        {
            "proxy": row.proxy,
            "title": row.title,
            "node_kind": row.node_kind,
            "tags": row.tags,
        }
        for row in menu
    ]


def _hints_payload(hints: dict[str, Any]) -> dict[str, Any]:
    return {
        "summary": (hints.get("summary") or "")[:600],
        "current_source": hints.get("current_source"),
        "focus_root": hints.get("focus_root"),
        "recent_turns": (hints.get("recent_turns") or [])[-4:],
        "recent_graph_changes": (hints.get("recent_graph_changes") or [])[-2:],
    }


def structure_references(
    utterance: str,
    menu: list[ResolutionMenuRow],
    *,
    routing_hints: dict[str, Any],
    ledger_by_name: dict[str, str],
) -> ReferenceResolutionResult:
    """Map utterance phrases to menu proxies via the reference_structure LLM."""
    if not (utterance or "").strip() or not menu:
        return ReferenceResolutionResult(references=[])

    system = load_prompt("reference_structure.md")
    user = json.dumps(
        {
            "utterance": utterance,
            "candidates": _menu_payload(menu),
            "routing_hints": _hints_payload(routing_hints),
            "ledger_names": list(ledger_by_name.keys()),
            "proxy_range": f"1..{len(menu)} or {NO_MATCH_PROXY} for no match",
        },
        ensure_ascii=False,
    )
    prompt = ChatPromptTemplate.from_messages([("system", system), ("human", "{payload}")])
    chain = prompt | structured_llm(
        ReferenceResolutionResult,
        caller="reference_structure",
        max_tokens=1024,
    )
    try:
        result = chain.invoke({"payload": user})
    except RuntimeError:
        _log.warning(
            "reference_structure failed; returning empty references (fail closed)",
            exc_info=True,
        )
        return ReferenceResolutionResult(references=[])
    max_proxy = len(menu)
    cleaned: list[ReferenceMention] = []
    for ref in result.references or []:
        proxy = int(ref.proxy)
        if proxy != NO_MATCH_PROXY and (proxy < 1 or proxy > max_proxy):
            proxy = NO_MATCH_PROXY
        cleaned.append(ReferenceMention(mention=ref.mention or "", proxy=proxy, kind=ref.kind))
    return ReferenceResolutionResult(references=cleaned)


def _scorer_node_for_bind(store: Store, node_id: str) -> ScorerNode:
    """Frontier row for mention-query bind (kind + gist/body text for the decision scorer)."""
    node = store.get_node(node_id)
    kind = node.node_kind.value
    body = (node.description or "").strip()
    if body:
        desc = f"{kind}: {body[:800]}"
    else:
        desc = f"{kind}: {node.title[:180]}"
    return ScorerNode(
        id=node.id,
        title=node.title,
        node_kind=kind,
        description=desc,
    )


def _semantic_bind_seed_node_ids(
    store: Store,
    project_id: str,
    query: ScorerNode,
    scorer: Any,
    *,
    max_seeds: int,
    min_score: float,
    max_candidates: int,
) -> list[str]:
    """Top project nodes by scorer for a −1 mention (extra BFS seeds; menu unchanged)."""
    candidates: list[ScorerNode] = []
    for node in store.list_nodes(project_id):
        candidates.append(_scorer_node_for_bind(store, node.id))
        if len(candidates) >= max_candidates:
            break
    if not candidates:
        return []
    probs = scorer.score(query, candidates)
    ranked = sorted(probs.items(), key=lambda item: item[1], reverse=True)
    seeds: list[str] = []
    for nid, score in ranked:
        if score < min_score or len(seeds) >= max_seeds:
            break
        seeds.append(str(nid))
    return seeds


def rerank_bind_name(
    store: Store,
    project_id: str,
    name: str,
    seed_ids: list[str],
    *,
    genesis_id: str | None,
) -> str | None:
    """Bind a mention via mention-query BGE BFS (seeds, then neighbor waves); None if ambiguous."""
    name = (name or "").strip()
    if not name:
        return None

    max_depth = settings.RESOLUTION_BIND_MAX_DEPTH
    top_k = max(1, settings.RESOLUTION_BIND_TOP_K)
    max_nodes = settings.RESOLUTION_BIND_MAX_NODES_SCORED
    min_score = settings.RESOLUTION_BIND_MIN_SCORE

    query = ScorerNode(
        id="__ref_query__",
        title=name,
        node_kind="GENE",
        description=name,
    )
    scorer = get_decision_scorer()

    seeds: list[str] = []

    def _project_node_id(nid: str) -> str | None:
        try:
            node = store.get_node(nid)
        except NotFoundError:
            return None
        if node.project_id != project_id:
            return None
        return node.id

    if genesis_id:
        gid = _project_node_id(str(genesis_id).strip())
        if gid:
            seeds.append(gid)
    for raw in seed_ids:
        sid = _project_node_id(str(raw or "").strip())
        if sid and sid not in seeds:
            seeds.append(sid)
    for sid in _semantic_bind_seed_node_ids(
        store,
        project_id,
        query,
        scorer,
        max_seeds=top_k,
        min_score=min_score,
        max_candidates=max_nodes,
    ):
        if sid not in seeds:
            seeds.append(sid)
    if not seeds:
        return None

    visited: set[str] = set()
    all_probs: dict[str, float] = {}
    nodes_scored = 0
    frontier: list[str] = list(seeds)
    depth = 0

    def _accept_from_accumulated() -> str | None:
        ranked = sorted(all_probs.items(), key=lambda item: item[1], reverse=True)
        if not ranked:
            return None
        best_id, best_score = ranked[0]
        if best_score < min_score:
            return None
        if len(ranked) > 1 and ranked[1][1] >= best_score * 0.92:
            return None
        return best_id if best_score >= max(min_score, 0.35) else None

    while frontier:
        batch: list[str] = []
        for nid in frontier:
            if nid in visited:
                continue
            if _project_node_id(nid) is None:
                continue
            batch.append(nid)
        if not batch:
            break
        remaining = max_nodes - nodes_scored
        if remaining <= 0:
            break
        if len(batch) > remaining:
            batch = batch[:remaining]

        visited.update(batch)
        nodes_scored += len(batch)
        front = [_scorer_node_for_bind(store, nid) for nid in batch]
        probs = scorer.score(query, front)
        all_probs.update(probs)

        bound = _accept_from_accumulated()
        if bound:
            return bound

        if depth >= max_depth:
            break

        hop_ranked = sorted(probs.items(), key=lambda item: item[1], reverse=True)
        expand_from = [nid for nid, _ in hop_ranked[:top_k]]

        next_frontier: list[str] = []
        seen_next: set[str] = set()
        for eid in expand_from:
            for nid in store.neighbors(eid):
                if nid in visited or nid in seen_next:
                    continue
                if _project_node_id(nid) is None:
                    continue
                seen_next.add(nid)
                next_frontier.append(nid)

        frontier = next_frontier
        depth += 1

    return None
