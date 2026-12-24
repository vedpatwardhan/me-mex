"""Graph reference resolution before Supervisor routing (v2).

Turn-graph slice (see ``resolve_references_node`` in ``turn/graph.py``):

1. **build_turn_context** — briefing, ``routing_hints``, capped ``graph_candidates``, fields.
2. **resolve_graph_references** (this module) — turn utterance + pins + session ledger →
   ``resolved_refs`` (concrete node ids, symbols, unresolved names).
3. **apply_resolved_refs_to_context** — merge ``resolved_refs`` back into ``routing_context``
   (widen ``selected_node_ids``, backfill ``graph_candidates``) so Supervisor/link workers
   see resolved nodes without a second resolve pass.

**routing_hints** (on ``routing_context`` and echoed on ``resolved_refs``) is a *session
snapshot for routing*: ``current_source``, ``focus_root``, ``recent_turns``, etc. It
helps the structurer LLM disambiguate deixis (“it”, “this paper”); it is *not* a second
list of authoritative node ids (those come from UI pins + ledger only).
"""

from __future__ import annotations

from typing import Any

from app.agents.routing.context_preprocessor import project_scope_complete
from app.agents.routing.reference_resolution import (
    NO_MATCH_PROXY,
    bind_unique_title_match,
    build_resolution_menu,
    collect_authoritative_ids,
    invoke_structure_references,
    proxy_to_node_id,
    rerank_bind_name,
)
from app.agents.session.session_plane import load_ref_bindings_by_name
from app.agents.turn.state import ResolvedRefs, empty_resolved_refs
from app.db import Store


def _track_node(node_ids: list[str], nid: str | None) -> None:
    if nid and nid not in node_ids:
        node_ids.append(nid)


def _resolve_name_outside_menu(
    store: Store,
    project_id: str,
    name: str,
    *,
    ledger_by_name: dict[str, str],
    seed_node_ids: list[str],
    genesis_id: str | None,
    pass_by_name: dict[str, str],
    unresolved: list[str],
) -> None:
    """Bind a free-text name when the structurer returned proxy ``-1`` (no menu match).

    Order: session **ref_bindings** ledger → exact project title → BGE rerank on a
    small neighbor frontier seeded from ids we already trust this turn.
    """
    if name in ledger_by_name:
        nid = ledger_by_name[name]
        pass_by_name[name] = nid
        _track_node(seed_node_ids, nid)
        return
    bound = bind_unique_title_match(store, project_id, name) or rerank_bind_name(
        store,
        project_id,
        name,
        seed_node_ids,
        genesis_id=genesis_id,
    )
    if bound:
        pass_by_name[name] = bound
        _track_node(seed_node_ids, bound)
    else:
        unresolved.append(name)


def resolve_graph_references(
    *,
    store: Store,
    project_id: str,
    routing_context: dict[str, Any],
    utterance: str = "",
    extra_names: list[str] | None = None,
    thread_id: str = "",
    turn_id: str = "",
) -> ResolvedRefs:
    """Produce ``resolved_refs`` for one turn before the Supervisor runs.

    Args:
        store: Project graph store.
        project_id: Active project.
        routing_context: Output of ``build_turn_context`` (hints, selected nodes, fields).
        utterance: User message text (``TurnState.text``).
        extra_names: Legacy hook for explicit names; normal dock turns use ``utterance`` only.
        thread_id / turn_id: Session checkpoint keys for ref ledger read/write.

    Returns:
        ``ResolvedRefs``: ``node_ids``, ``by_name``, ``unresolved_names``, ``symbols``,
        ``ui_selected``, and a copy of ``routing_hints``.
    """
    out = empty_resolved_refs()

    # Session snapshot for routing (deixis / “what we were just talking about”).
    hints = dict(routing_context.get("routing_hints") or {})
    out["routing_hints"] = hints

    ui = [str(x) for x in (routing_context.get("selected_node_ids") or []) if x]
    out["ui_selected"] = ui

    project = store.get_project(project_id)
    genesis_id = project.genesis_node_id or None
    if genesis_id:
        # Well-known symbol; Supervisor prompts may say “Genesis” without a graph search.
        out["symbols"]["genesis"] = genesis_id

    # **collect_authoritative_ids**: ids we trust *before* parsing the utterance —
    # UI ``selected_node_ids`` ∪ nodes seen in this thread’s transcript window
    # (``ref_bindings`` / ``load_ref_node_ids``). Also returns name→id ledger for hints.
    auth_ids, ledger_by_name = collect_authoritative_ids(
        store=store,
        project_id=project_id,
        selected_node_ids=ui,
        thread_id=thread_id,
    )

    # **build_resolution_menu**: numbered proxy rows (1..N, -1 = none) from those ids,
    # tagged with genesis / focus / current_source from **routing_hints** for the structurer.
    menu = build_resolution_menu(
        store,
        project_id,
        auth_ids,
        hints,
        genesis_id=genesis_id,
    )

    node_ids: list[str] = list(auth_ids)
    pass_by_name: dict[str, str] = {}
    unresolved: list[str] = []

    # **invoke_structure_references**: LLM (or offline heuristic) maps utterance phrases
    # to menu proxies + ``-1``; uses routing_hints + ledger name list as context only.
    structured = invoke_structure_references(
        utterance,
        menu,
        routing_hints=hints,
        ledger_by_name=ledger_by_name,
    )

    for ref in structured.references or []:
        mention = (ref.mention or "").strip()
        if ref.proxy != NO_MATCH_PROXY:
            nid = proxy_to_node_id(menu, int(ref.proxy))
            _track_node(node_ids, nid)
            if nid and mention:
                pass_by_name[mention] = nid
            continue
        if mention:
            _resolve_name_outside_menu(
                store,
                project_id,
                mention,
                ledger_by_name=ledger_by_name,
                seed_node_ids=node_ids,
                genesis_id=genesis_id,
                pass_by_name=pass_by_name,
                unresolved=unresolved,
            )

    for name in [n.strip() for n in (extra_names or []) if (n or "").strip()]:
        if name in pass_by_name or name in unresolved:
            continue
        _resolve_name_outside_menu(
            store,
            project_id,
            name,
            ledger_by_name=ledger_by_name,
            seed_node_ids=node_ids,
            genesis_id=genesis_id,
            pass_by_name=pass_by_name,
            unresolved=unresolved,
        )

    # Merge prior transcript-window bindings with what we bound this pass.
    session_by_name = load_ref_bindings_by_name(thread_id) if thread_id else {}
    merged_by_name = {**session_by_name, **pass_by_name}
    out["by_name"] = merged_by_name
    out["bindings_this_turn"] = dict(pass_by_name)
    out["unresolved_names"] = list(dict.fromkeys(unresolved))
    out["node_ids"] = list(dict.fromkeys([*node_ids, *merged_by_name.values()]))
    if genesis_id and genesis_id not in out["node_ids"]:
        out["node_ids"].append(genesis_id)
    return out


def introduction_complete_for_project(store: Store, project_id: str) -> bool:
    """Whether P1 project scope is satisfied for graph writes."""
    project = store.get_project(project_id)
    return project_scope_complete(project.introduction)
