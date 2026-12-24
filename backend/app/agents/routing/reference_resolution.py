"""Reference resolution v2: menu, LLM structurer, BGE rerank bind."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from typing import Any

from langchain_core.prompts import ChatPromptTemplate

from app.agents.routing.context_preprocessor import graph_candidate_row
from app.agents.session.session_plane import load_ref_bindings_by_name, load_ref_node_ids
from app.agents.workers import _scorer_node
from app.config import settings
from app.db import Store
from app.errors import NotFoundError
from app.llm.runnables import structured_llm
from app.llm.schemas import ReferenceMention, ReferenceResolutionResult
from app.prompts import load_prompt
from app.services.decision_scorer import ScorerNode, get_decision_scorer

NO_MATCH_PROXY = -1
_DEIXIS_RE = re.compile(
    r"\b(it|this|that|the one we approved|the paper|this paper|that paper)\b",
    re.IGNORECASE,
)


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

    # Hints label rows for deixis; they do not add new node ids to ordered_ids.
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
        # Shown to the structurer in ``_menu_payload``; not used for binding by themselves.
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


def structure_references_heuristic(
    utterance: str,
    menu: list[ResolutionMenuRow],
    *,
    ledger_by_name: dict[str, str],
    routing_hints: dict[str, Any],
) -> ReferenceResolutionResult:
    """Deterministic structurer for stub/offline tests."""
    text = (utterance or "").strip()
    lower = text.lower()
    refs: list[ReferenceMention] = []
    used_proxies: set[int] = set()

    for name, node_id in ledger_by_name.items():
        if name.lower() in lower:
            proxy = next((r.proxy for r in menu if r.node_id == node_id), NO_MATCH_PROXY)
            if proxy not in used_proxies and proxy != NO_MATCH_PROXY:
                refs.append(ReferenceMention(mention=name, proxy=proxy, kind="name"))
                used_proxies.add(proxy)

    for row in menu:
        if row.title and row.title.lower() in lower and row.proxy not in used_proxies:
            refs.append(ReferenceMention(mention=row.title, proxy=row.proxy, kind="name"))
            used_proxies.add(row.proxy)

    if re.search(r"\bgenesis\b", lower, re.IGNORECASE):
        row = next((r for r in menu if "genesis" in r.tags), None)
        if row and row.proxy not in used_proxies:
            refs.append(ReferenceMention(mention="Genesis", proxy=row.proxy, kind="symbol"))
            used_proxies.add(row.proxy)

    if _DEIXIS_RE.search(text):
        current_rows = [r for r in menu if "current_source" in r.tags]
        if len(current_rows) == 1 and current_rows[0].proxy not in used_proxies:
            refs.append(ReferenceMention(mention="it", proxy=current_rows[0].proxy, kind="deixis"))
            used_proxies.add(current_rows[0].proxy)
        else:
            refs.append(ReferenceMention(mention="it", proxy=NO_MATCH_PROXY, kind="deixis"))

    return ReferenceResolutionResult(references=refs)


def structure_references(
    utterance: str,
    menu: list[ResolutionMenuRow],
    *,
    routing_hints: dict[str, Any],
    ledger_by_name: dict[str, str],
) -> ReferenceResolutionResult:
    """LLM structurer when live; heuristic otherwise."""
    if not (utterance or "").strip() or not menu:
        return ReferenceResolutionResult(references=[])

    if settings.CHAT_LLM_MODE != "live" or not settings.colab_inference_configured:
        return structure_references_heuristic(
            utterance,
            menu,
            ledger_by_name=ledger_by_name,
            routing_hints=routing_hints,
        )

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
        return structure_references_heuristic(
            utterance,
            menu,
            ledger_by_name=ledger_by_name,
            routing_hints=routing_hints,
        )
    max_proxy = len(menu)
    cleaned: list[ReferenceMention] = []
    for ref in result.references or []:
        proxy = int(ref.proxy)
        if proxy != NO_MATCH_PROXY and (proxy < 1 or proxy > max_proxy):
            proxy = NO_MATCH_PROXY
        cleaned.append(ReferenceMention(mention=ref.mention or "", proxy=proxy, kind=ref.kind))
    return ReferenceResolutionResult(references=cleaned)


def build_rerank_frontier(
    store: Store,
    project_id: str,
    seed_ids: list[str],
    *,
    genesis_id: str | None,
) -> list[str]:
    """Bounded neighbor expansion for BGE rerank (mechanical, no LLM)."""
    cap = settings.RESOLUTION_RERANK_CAP
    seeds: list[str] = []
    if genesis_id:
        seeds.append(genesis_id)
    for sid in seed_ids:
        s = str(sid or "").strip()
        if s and s not in seeds:
            seeds.append(s)
    frontier: list[str] = []
    seen = set(seeds)
    for seed in seeds:
        for nid in store.neighbors(seed):
            if nid in seen:
                continue
            seen.add(nid)
            try:
                node = store.get_node(nid)
            except NotFoundError:
                continue
            if node.project_id != project_id:
                continue
            frontier.append(nid)
            if len(frontier) >= cap:
                return frontier
    return frontier


def bind_unique_title_match(store: Store, project_id: str, name: str) -> str | None:
    """Return node id when exactly one project node title matches ``name`` (case-insensitive)."""
    needle = (name or "").strip().lower()
    if not needle:
        return None
    hits: list[str] = []
    for node in store.list_nodes(project_id):
        if (node.title or "").strip().lower() == needle:
            hits.append(node.id)
            if len(hits) > 1:
                return None
    return hits[0] if len(hits) == 1 else None


def rerank_bind_name(
    store: Store,
    project_id: str,
    name: str,
    seed_ids: list[str],
    *,
    genesis_id: str | None,
) -> str | None:
    """BGE reranker bind for one name string; None if ambiguous."""
    name = (name or "").strip()
    if not name:
        return None
    frontier_ids = build_rerank_frontier(store, project_id, seed_ids, genesis_id=genesis_id)
    if not frontier_ids:
        return None
    front = [_scorer_node(store, nid) for nid in frontier_ids]
    query = ScorerNode(
        id="__ref_query__",
        title=name,
        node_kind="GENE",
        gist=name,
        description=name,
    )
    probs = get_decision_scorer().score(query, front)
    ranked = sorted(probs.items(), key=lambda item: item[1], reverse=True)
    if not ranked:
        return None
    best_id, best_score = ranked[0]
    if best_score < settings.RESOLUTION_BIND_MIN_SCORE:
        return None
    if len(ranked) > 1 and ranked[1][1] >= best_score * 0.92:
        return None
    if name.lower() in (store.get_node(best_id).title or "").lower():
        return best_id
    return best_id if best_score >= max(settings.RESOLUTION_BIND_MIN_SCORE, 0.35) else None


_reference_structure_override: ReferenceResolutionResult | None = None


def set_reference_structure_override(result: ReferenceResolutionResult | None) -> None:
    global _reference_structure_override
    _reference_structure_override = result


def invoke_structure_references(
    utterance: str,
    menu: list[ResolutionMenuRow],
    *,
    routing_hints: dict[str, Any],
    ledger_by_name: dict[str, str],
) -> ReferenceResolutionResult:
    """Entry point for tests; dispatches to LLM, heuristic, or override."""
    if _reference_structure_override is not None:
        return _reference_structure_override
    return structure_references(
        utterance,
        menu,
        routing_hints=routing_hints,
        ledger_by_name=ledger_by_name,
    )
