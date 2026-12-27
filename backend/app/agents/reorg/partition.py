"""Partition LLM for crowded hub split (runs on approve, not propose)."""

from __future__ import annotations

import json
import logging
from typing import Any

from app.config import settings
from app.db import ToolContext
from app.graph.mutable_parent import is_genesis_node
from app.graph.mutable_tree import MutableTreeIndex
from app.graph.reorg_rewire import (
    finalize_rewire_edges,
    hub_neighbor_ids,
    max_allowed_sub_concepts,
    merge_partition_to_engine_rewires,
    normalize_partition_singleton_subs,
    partition_rewire_assignment_kind,
    repair_partition_self_loop_rewires,
    summarize_partition_rewire_plan,
    validate_reorg_partition,
)
from app.llm.schemas.reorg import ReorgPartitionPayload
from app.models import NodeKind
from app.prompts import load_prompt
from app.services.llm_gateway import llm_gateway
from app.services.prompt_mapper import PromptIdMapper

_log = logging.getLogger("memex.reorg.partition")


def _reorg_split_strategy_block(is_genesis: bool) -> tuple[str, str]:
    if is_genesis:
        block = (
            "### GENESIS WRAPPER SPLIT\n"
            "- Mint **new** sub-hubs under Genesis; neighbors rewire to subs or stay on Genesis (overflow).\n"
            "- Overflow alias for rewires that stay on Genesis: **EVERYTHING**.\n"
        )
        overflow_alias = "EVERYTHING"
    else:
        block = (
            "### REPLACEMENT SPLIT\n"
            "- **`sub_1` reuses the split target node id** — assign the largest cluster via "
            '`connect_to_sub_alias`: `"sub_1"`.\n'
            "- Mint `sub_2+` as sibling hubs under the same tree parent.\n"
            "- Overflow alias: **ANCESTOR** (promote to tree parent).\n"
        )
        overflow_alias = "ANCESTOR"
    return block, overflow_alias


def _partition_fixup_user_message(
    errors: list[str],
    *,
    is_replacement_split: bool,
) -> str:
    lines = [
        "Your partition JSON failed validation. Fix and return a complete response.",
        "Errors:",
        *[f"- {e}" for e in errors],
    ]
    if is_replacement_split:
        lines.append(
            'Replacement split: parent-id reuse is connect_to_sub_alias "sub_1" only — '
            "not connect_to_existing_neighbor_index equal to neighbor_index."
        )
    return "\n".join(lines)


def _neighbor_entries_for_hub(
    ctx: ToolContext,
    hub_id: str,
    tree: MutableTreeIndex,
) -> list[dict[str, Any]]:
    allowed = hub_neighbor_ids(ctx.store, ctx.project_id, hub_id)
    entries: list[dict[str, Any]] = []
    for nb_id in sorted(allowed):
        nb = ctx.store.get_node(nb_id)
        if nb.node_kind == NodeKind.ROOT:
            continue
        is_imm = nb.node_kind == NodeKind.CONCEPT_I or bool(nb.metadata.get("immutable"))
        entries.append(
            {
                "id": nb.id,
                "title": nb.title,
                "description": nb.description,
                "is_immutable": is_imm,
                "node_kind": nb.node_kind.value,
                "subtree_mut_height": tree.subtree_mut_height.get(nb_id, 0),
            }
        )
    return entries


def build_split_command_for_hub(
    ctx: ToolContext,
    hub_id: str,
    user_guidance: str,
    *,
    mode: str = "max_coverage",
) -> dict[str, Any] | None:
    """Run partition LLM and return a ``SPLIT_CONCEPT`` command dict."""
    guidance = (user_guidance or "").strip()
    if not guidance:
        return None

    target_node = ctx.store.get_node(hub_id)
    ctx.store.assert_mutable(hub_id)
    tree = MutableTreeIndex(ctx.store, ctx.project_id)
    neighbors = _neighbor_entries_for_hub(ctx, hub_id, tree)
    n_neighbors = len(neighbors)
    if n_neighbors < 1:
        return None

    tau = settings.DEGREE_THRESHOLD
    max_allowed_subs = max_allowed_sub_concepts(n_neighbors)
    is_genesis_hub = is_genesis_node(target_node)
    split_strategy_block, overflow_alias = _reorg_split_strategy_block(is_genesis_hub)
    overflow_target_label = "Genesis" if is_genesis_hub else "the tree ancestor"

    system_partition = load_prompt(
        "graph_reorg_partition",
        department_name="Graph Navigator",
        node_id=target_node.id,
        mode=mode,
        split_strategy_block=split_strategy_block,
        overflow_target_label=overflow_target_label,
        min_sub_concepts=1,
        min_sub_neighbors=2,
        max_allowed_sub_concepts=max_allowed_subs,
        neighbor_count=n_neighbors,
        user_partition_guidance=guidance,
    )

    rewire_mapper = PromptIdMapper(prefix="concept")
    indexed_neighbors: list[dict[str, Any]] = []
    for nb in neighbors:
        nb_idx = rewire_mapper.register(nb["id"])
        entry = dict(nb)
        entry["neighbor_index"] = nb_idx
        entry.pop("id", None)
        indexed_neighbors.append(entry)

    is_replacement_split = not is_genesis_hub
    mutable_indices = sorted(
        entry["neighbor_index"] for entry in indexed_neighbors if not entry.get("is_immutable")
    )
    wiring_lines = [
        f"Mutable neighbor batch indices (valid connect_to_existing_neighbor_index targets): {mutable_indices}",
    ]
    if is_replacement_split:
        wiring_lines.append(
            'Replacement split: largest cluster → connect_to_sub_alias "sub_1" '
            "(engine reuses this hub's node id). Never self-wire."
        )

    user_partition = "\n\n".join(
        [
            f"Target over-clustered mutable concept: '{target_node.title}' (ID: {target_node.id})",
            f"Current Description: {target_node.description}",
            f"Reorganization Mode: {mode}",
            f"Partition neighbors (excl. parent): n = {n_neighbors} (threshold τ = {tau}; max subs ≤ {max_allowed_subs})",
            *wiring_lines,
            f"Target Neighbors to Partition ({len(indexed_neighbors)} items):",
            json.dumps(indexed_neighbors, indent=2),
        ]
    )

    def _partition_payload_mutator(raw: dict[str, Any]) -> dict[str, Any]:
        repaired, _notes = repair_partition_self_loop_rewires(
            raw, is_replacement_split=is_replacement_split
        )
        return repaired

    messages: list[dict[str, str]] = [
        {"role": "system", "content": system_partition},
        {"role": "user", "content": user_partition},
    ]
    partition_attempts = 3
    payload: ReorgPartitionPayload | None = None
    formulated_subs: list[dict[str, Any]] = []
    overflow_raw: list[dict[str, Any]] = []
    sub_rewired_raw: list[dict[str, Any]] = []

    for attempt in range(1, partition_attempts + 1):
        try:
            payload = llm_gateway.generate_structured_completion(
                messages,
                ReorgPartitionPayload,
                temperature=0.2,
                max_tokens=settings.REORG_PARTITION_MAX_TOKENS,
                max_retries=2,
                enable_reasoning=settings.REORG_PARTITION_ENABLE_REASONING,
                caller=f"reorg.partition.{mode}",
                payload_mutator=_partition_payload_mutator,
            )
        except Exception as exc:
            if attempt >= partition_attempts:
                raise RuntimeError(f"Partition failed for {hub_id}: {exc}") from exc
            messages.append(
                {
                    "role": "user",
                    "content": _partition_fixup_user_message(
                        [str(exc)], is_replacement_split=is_replacement_split
                    ),
                }
            )
            continue

        formulated_subs = [s.model_dump() for s in payload.sub_concepts]
        overflow_raw = [o.model_dump() for o in payload.overflow_neighbors]
        sub_rewired_raw = [r.model_dump() for r in payload.rewired_edges]
        formulated_subs, overflow_raw, sub_rewired_raw, _demotions = (
            normalize_partition_singleton_subs(formulated_subs, overflow_raw, sub_rewired_raw)
        )

        mutable_neighbor_indices = {
            entry["neighbor_index"] for entry in indexed_neighbors if not entry.get("is_immutable")
        }
        ok, validation_errors = validate_reorg_partition(
            formulated_subs,
            overflow_raw,
            sub_rewired_raw,
            neighbor_count=n_neighbors,
            mutable_neighbor_indices=mutable_neighbor_indices,
        )
        if ok:
            break
        if attempt >= partition_attempts:
            _log.warning(
                "Partition validation failed for %s after %s attempts: %s",
                hub_id,
                partition_attempts,
                validation_errors,
            )
            return None
        messages.append(
            {
                "role": "user",
                "content": _partition_fixup_user_message(
                    validation_errors, is_replacement_split=is_replacement_split
                ),
            }
        )

    if payload is None:
        return None

    merged_raw = merge_partition_to_engine_rewires(sub_rewired_raw, overflow_raw, overflow_alias)
    rewired: list[dict[str, Any]] = []
    overflow_neighbor_ids: list[str] = []
    for r in merged_raw:
        neighbor_idx = r.get("neighbor_index")
        real_nb_id = rewire_mapper.to_id(neighbor_idx)
        if not real_nb_id:
            continue
        alias = (r.get("connect_to_sub_alias") or "").strip()
        existing_idx = r.get("connect_to_existing_neighbor_index")
        connect_to_target_id = None
        if existing_idx is not None:
            connect_to_target_id = rewire_mapper.to_id(existing_idx)
        if alias.upper() == overflow_alias.upper():
            overflow_neighbor_ids.append(real_nb_id)
        row: dict[str, Any] = {
            "neighbor_index": neighbor_idx,
            "neighbor_id": real_nb_id,
            "connect_to_sub_alias": alias,
            "connect_to_existing_neighbor_index": existing_idx,
            "connect_to_target_id": connect_to_target_id,
            "description": r.get("description", ""),
        }
        row["assignment_kind"] = partition_rewire_assignment_kind(
            row, overflow_alias=overflow_alias
        )
        rewired.append(row)

    partition_ids = [nb["id"] for nb in neighbors]
    rewired = finalize_rewire_edges(
        ctx.store,
        ctx.project_id,
        hub_id,
        rewired,
        is_genesis_split=is_genesis_hub,
        explicit_neighbor_ids=partition_ids,
    )
    for row in rewired:
        if not row.get("assignment_kind"):
            row["assignment_kind"] = partition_rewire_assignment_kind(
                row, overflow_alias=overflow_alias
            )

    summarize_partition_rewire_plan(
        rewired,
        overflow_alias=overflow_alias,
        new_sub_concepts=formulated_subs,
    )

    return {
        "action": "SPLIT_CONCEPT",
        "concept_id": target_node.id,
        "parent_title": payload.parent_title,
        "parent_description": payload.parent_description,
        "sub_concepts": formulated_subs,
        "rewired_edges": rewired,
        "partition_neighbor_ids": partition_ids,
        "overflow_neighbor_ids": overflow_neighbor_ids,
    }
