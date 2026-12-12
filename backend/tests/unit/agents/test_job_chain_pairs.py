"""Unit tests for generic job-chain context materialization (T3, T4)."""

from app.agents.job_chain import materialize_successor_context


def test_intradoc_predecessor_sets_root_for_link_successor():
    pending = {
        "worker": "link",
        "dispatch_context": {"custom_fields": {}, "supervisor_decision": {}},
    }
    preds = [
        {
            "job_id": "job_intra",
            "worker": "intradoc",
            "output": {"root_id": "root_paper", "source_url": "https://arxiv.org/pdf/1"},
        }
    ]
    ctx, err = materialize_successor_context(pending, preds)
    assert err == ""
    assert ctx is not None
    assert ctx["custom_fields"]["root_id"] == "root_paper"


def test_link_predecessor_passes_root_hint_for_reorg():
    pending = {
        "worker": "reorg",
        "dispatch_context": {"custom_fields": {}, "supervisor_decision": {}},
    }
    preds = [
        {
            "job_id": "job_link",
            "worker": "link",
            "output": {"root_id": "root_a", "graph_write": True},
        }
    ]
    ctx, err = materialize_successor_context(pending, preds)
    assert err == ""
    assert ctx is not None
    assert ctx["supervisor_decision"].get("root_id") == "root_a"
