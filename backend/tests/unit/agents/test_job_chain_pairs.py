"""Unit tests for generic job-chain context materialization (T3, T4)."""

from app.agents.jobs.job_chain import materialize_successor_context


def test_intradoc_predecessor_sets_root_for_link_successor(store, project):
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
    ctx, err = materialize_successor_context(pending, preds, store=store, project_id=project.id)
    assert err == ""
    assert ctx is not None
    assert ctx["supervisor_decision"]["root_id"] == "root_paper"


def test_link_ignores_wrong_extra_source_predecessor_for_root(store, project):
    pending = {
        "worker": "link",
        "dispatch_context": {
            "custom_fields": {"paper": "https://arxiv.org/pdf/2"},
            "supervisor_decision": {
                "source_field": "paper",
                "source_reference": "https://arxiv.org/pdf/2",
            },
        },
    }
    preds = [
        {
            "job_id": "job_gist_1",
            "worker": "gist",
            "output": {
                "root_id": "root_paper_1",
                "source_url": "https://arxiv.org/pdf/1",
            },
        },
        {
            "job_id": "job_intra_2",
            "worker": "intradoc",
            "output": {
                "root_id": "root_paper_2",
                "source_url": "https://arxiv.org/pdf/2",
            },
        },
    ]
    ctx, err = materialize_successor_context(pending, preds, store=store, project_id=project.id)
    assert err == ""
    assert ctx is not None
    assert ctx["supervisor_decision"]["root_id"] == "root_paper_2"


def test_link_predecessor_passes_root_hint_for_reorg(store, project):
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
    ctx, err = materialize_successor_context(pending, preds, store=store, project_id=project.id)
    assert err == ""
    assert ctx is not None
    assert ctx["supervisor_decision"].get("root_id") == "root_a"
