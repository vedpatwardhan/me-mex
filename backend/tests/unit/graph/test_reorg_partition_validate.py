"""Validator and merge for three-list reorg partition."""

from app.graph.reorg_rewire import (
    merge_partition_to_engine_rewires,
    normalize_partition_singleton_subs,
    repair_partition_self_loop_rewires,
    summarize_partition_rewire_plan,
    validate_reorg_partition,
)


def test_validate_accepts_sub_and_overflow_split():
    subs = [
        {"sub_id_alias": "sub_1", "title": "A", "description": "d"},
        {"sub_id_alias": "sub_2", "title": "B", "description": "d"},
    ]
    overflow = [{"neighbor_index": 5, "rationale": "outlier"}]
    edges = [{"neighbor_index": i, "connect_to_sub_alias": "sub_1"} for i in (1, 2)] + [
        {"neighbor_index": i, "connect_to_sub_alias": "sub_2"} for i in (3, 4)
    ]
    ok, errs = validate_reorg_partition(subs, overflow, edges, neighbor_count=5)
    assert ok, errs


def test_validate_rejects_empty_assignment():
    ok, _errs = validate_reorg_partition([], [], [], neighbor_count=5)
    assert not ok


def test_repair_replacement_self_loop_rewrites_to_sub_1():
    raw = {
        "parent_title": "Hub",
        "parent_description": "d",
        "sub_concepts": [{"sub_id_alias": "sub_1", "title": "A", "description": "d"}],
        "overflow_neighbors": [],
        "rewired_edges": [
            {"neighbor_index": 1, "connect_to_existing_neighbor_index": 1},
        ],
    }
    repaired, notes = repair_partition_self_loop_rewires(raw, is_replacement_split=True)
    edge = repaired["rewired_edges"][0]
    assert edge.get("connect_to_sub_alias") == "sub_1"
    assert notes


def test_summarize_partition_rewire_plan_mint_vs_reuse():
    edges = [
        {"connect_to_sub_alias": "sub_1", "neighbor_index": 3},
        {"connect_to_sub_alias": "sub_1", "neighbor_index": 4, "assignment_kind": "mint"},
        {
            "connect_to_existing_neighbor_index": 1,
            "connect_to_target_id": "hub_existing",
            "neighbor_index": 2,
        },
        {"connect_to_sub_alias": "EVERYTHING", "neighbor_index": 5},
    ]
    summary = summarize_partition_rewire_plan(
        edges, overflow_alias="EVERYTHING", new_sub_concepts=[{"sub_id_alias": "sub_1"}]
    )
    assert summary["mint_assignment_count"] == 2
    assert summary["reuse_existing_assignment_count"] == 1


def test_merge_partition_overflow():
    merged = merge_partition_to_engine_rewires(
        [{"neighbor_index": 1, "connect_to_sub_alias": "sub_1"}],
        [{"neighbor_index": 2, "rationale": "orphan"}],
        "ANCESTOR",
    )
    assert len(merged) == 2
    assert merged[1]["connect_to_sub_alias"] == "ANCESTOR"


def test_normalize_singleton_demotes_sub():
    subs = [{"sub_id_alias": "sub_1", "title": "t", "description": "d"}]
    edges = [{"neighbor_index": 1, "connect_to_sub_alias": "sub_1"}]
    subs2, overflow, edges2, demotions = normalize_partition_singleton_subs(subs, [], edges)
    assert demotions
    assert not subs2
    assert overflow
    assert not edges2
