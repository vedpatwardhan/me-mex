"""In-place Supervisor prep on the canonical dock ``TurnContext`` (no parallel enriched blob)."""

from __future__ import annotations

from typing import Any

from app.agents.routing.referenced_nodes import referenced_node_row_map
from app.agents.routing.supervisor_routing_budget import (
    routing_binding_hints,
    supervisor_max_tokens,
)
from app.agents.turn.context import TurnContext
from app.db import Store

RoutingBinding = dict[str, Any]


def prepare_supervisor_fields(
    turn: TurnContext,
    project: Any,
    *,
    store: Store | None = None,
) -> RoutingBinding:
    """Write Supervisor-derived fields onto ``turn``; return binding hints for the user JSON payload."""
    fields = turn.get("custom_fields") or {}
    intro = (project.introduction or "").strip()
    turn["project_scope_status"] = "committed" if intro else "unset"
    turn["scope_approval_pending"] = False

    row_map: dict[str, dict[str, Any]] = {}
    if store is not None:
        row_map = referenced_node_row_map(store, project.id, turn)
    resolved = turn.get("resolved_refs") or {}
    pin_ids = list(
        dict.fromkeys(
            [
                *(turn.get("selected_node_ids") or []),
                *(resolved.get("node_ids") or []),
            ]
        )
    )
    turn.pop("pinned_root_id", None)
    for node_id in pin_ids:
        if row_map.get(str(node_id), {}).get("node_kind") == "ROOT":
            turn["pinned_root_id"] = str(node_id)
            break

    hints = routing_binding_hints(turn, store=store, project_id=project.id)
    url_field_count = len(hints.get("url_field_rows") or [])
    link_target_ids = [
        str(row["id"]) for row in (hints.get("link_target_rows") or []) if row.get("id")
    ]
    planning_contract: dict[str, Any] = {
        "url_field_count": url_field_count,
        "multi_url_requires_dispatch_tasks": url_field_count >= 2,
        "link_target_ids": link_target_ids,
        "dispatch_tasks_chain_examples": [
            "gist source_summary then link with target_ids for named hub",
            "intradoc source_analysis then link to graph target",
            "link then reorg on crowded_hub_rows target_id",
        ],
    }
    if url_field_count >= 2:
        planning_contract["required_dispatch_task_count"] = url_field_count
        planning_contract["url_field_keys"] = [
            str(row.get("field")) for row in (hints.get("url_field_rows") or []) if row.get("field")
        ]
    if url_field_count == 1 and link_target_ids:
        planning_contract["prefer_dispatch_tasks_for_source_and_link"] = True
    from app.agents.routing.planning_contract import enrich_planning_contract

    planning_contract = enrich_planning_contract(
        planning_contract=planning_contract,
        hints=hints,
        custom_fields=fields,
        project_scope_status=turn["project_scope_status"],
        routing_context=turn,
    )
    turn["planning_contract"] = planning_contract
    planning_contract["supervisor_max_tokens"] = supervisor_max_tokens(turn)
    return hints
