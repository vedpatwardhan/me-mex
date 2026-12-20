"""Graph reference resolution: menu, structurer LLM, BGE rerank (v2)."""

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
from app.agents.session.session_plane import (
    load_ref_bindings_by_name,
    record_ref_bindings,
    record_ref_node_entries,
)
from app.agents.turn.state import ResolvedRefs, empty_resolved_refs
from app.db import Store
from app.errors import NotFoundError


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
    """Resolve UI, ledger, utterance references before Supervisor routing."""
    out = empty_resolved_refs()
    hints = dict(routing_context.get("routing_hints") or {})
    out["routing_hints"] = hints

    ui = [str(x) for x in (routing_context.get("selected_node_ids") or []) if x]
    out["ui_selected"] = ui

    project = store.get_project(project_id)
    genesis_id = project.genesis_node_id or None
    if genesis_id:
        out["symbols"]["genesis"] = genesis_id

    auth_ids, ledger_by_name = collect_authoritative_ids(
        store=store,
        project_id=project_id,
        routing_context=routing_context,
        thread_id=thread_id,
    )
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
            if nid and nid not in node_ids:
                node_ids.append(nid)
            if nid and mention:
                pass_by_name[mention] = nid
            continue
        if not mention:
            continue
        if mention in ledger_by_name:
            nid = ledger_by_name[mention]
            pass_by_name[mention] = nid
            if nid not in node_ids:
                node_ids.append(nid)
            continue
        bound = bind_unique_title_match(store, project_id, mention) or rerank_bind_name(
            store,
            project_id,
            mention,
            node_ids,
            genesis_id=genesis_id,
        )
        if bound:
            pass_by_name[mention] = bound
            if bound not in node_ids:
                node_ids.append(bound)
        else:
            unresolved.append(mention)

    for name in [n.strip() for n in (extra_names or []) if (n or "").strip()]:
        if name in pass_by_name or name in unresolved:
            continue
        if name in ledger_by_name:
            nid = ledger_by_name[name]
            pass_by_name[name] = nid
            if nid not in node_ids:
                node_ids.append(nid)
            continue
        bound = bind_unique_title_match(store, project_id, name) or rerank_bind_name(
            store,
            project_id,
            name,
            node_ids,
            genesis_id=genesis_id,
        )
        if bound:
            pass_by_name[name] = bound
            if bound not in node_ids:
                node_ids.append(bound)
        else:
            unresolved.append(name)

    session_by_name = load_ref_bindings_by_name(thread_id) if thread_id else {}
    merged_by_name = {**session_by_name, **pass_by_name}
    out["by_name"] = merged_by_name
    out["unresolved_names"] = list(dict.fromkeys(unresolved))
    out["node_ids"] = list(dict.fromkeys([*node_ids, *merged_by_name.values()]))
    if genesis_id and genesis_id not in out["node_ids"]:
        out["node_ids"].append(genesis_id)

    if thread_id and turn_id and pass_by_name:
        record_ref_bindings(thread_id, turn_id=turn_id, by_name=pass_by_name)
    if thread_id and turn_id and out["node_ids"]:
        ledger_rows: list[dict[str, str]] = []
        for nid in out["node_ids"]:
            try:
                node = store.get_node(str(nid))
            except NotFoundError:
                continue
            if node.project_id != project_id:
                continue
            ledger_rows.append({"id": node.id, "title": node.title[:180]})
        if ledger_rows:
            record_ref_node_entries(thread_id, turn_id=turn_id, nodes=ledger_rows)
    return out


def introduction_complete_for_project(store: Store, project_id: str) -> bool:
    """Whether P1 project scope is satisfied for graph writes."""
    project = store.get_project(project_id)
    return project_scope_complete(project.introduction)
