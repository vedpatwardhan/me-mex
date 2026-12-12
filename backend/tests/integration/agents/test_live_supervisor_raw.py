"""Live Supervisor output before materializer (no structural plan synthesis)."""

import pytest
from app.agents.supervisor_routing_budget import (
    plan_incomplete,
    resolve_link_targets_from_binding_hints,
)
from app.agents.workers import (
    apply_protocol_overrides,
    build_supervisor_routing_context,
    invoke_supervisor_route,
    reconcile_supervisor_source_fields,
)
from app.config import settings
from app.models import Project

pytestmark = [pytest.mark.llm, pytest.mark.xdist_group(name="llm")]


def _skip_unless_live():
    if settings.CHAT_LLM_MODE != "live":
        pytest.skip("CHAT_LLM_MODE is not live (set in backend/.env.test)")
    if not settings.colab_inference_configured:
        pytest.skip("COLAB_INFERENCE_BASE_URL is not set in backend/.env.test")


def _supervisor_decision(
    utterance: str,
    fields: dict,
    *,
    graph_candidates: list | None = None,
    session_state: dict | None = None,
    routing_memory: dict | None = None,
    dock_turn: bool = True,
) -> dict:
    _skip_unless_live()
    project = Project(
        _id="live-raw-supervisor",
        name="chain",
        introduction="Robotics research on graph-grounded papers.",
    )
    context = {
        "dock_turn": dock_turn,
        "custom_fields": fields,
        "graph_candidates": graph_candidates or [],
        "session_state": session_state
        or {
            "active_jobs": [],
            "recent_jobs": [],
            "pending_approval_count": 0,
        },
        "routing_memory": routing_memory or {},
        "project_scope_status": "committed",
    }
    routing_context, hints = build_supervisor_routing_context(context, project)
    decision = invoke_supervisor_route(
        utterance, routing_context, project=project, routing_binding=hints
    )
    decision = apply_protocol_overrides(decision, text=utterance, fields=fields)
    decision = reconcile_supervisor_source_fields(decision, text=utterance, fields=fields)
    decision = resolve_link_targets_from_binding_hints(decision, routing_context)
    assert not plan_incomplete(decision, routing_context), decision.model_dump()
    return decision.model_dump()


def _assert_gist_genesis_chain(raw: dict, *, source_substr: str) -> None:
    tasks = raw.get("dispatch_tasks") or []
    workers = [t.get("worker") for t in tasks]
    assert "gist" in workers and "link" in workers, raw
    gist_rows = [t for t in tasks if t.get("worker") == "gist"]
    link_rows = [t for t in tasks if t.get("worker") == "link"]
    assert len(gist_rows) >= 1 and len(link_rows) >= 1
    assert source_substr in str(gist_rows[0].get("source_reference") or "")
    link = link_rows[0]
    assert link.get("defer") is True
    assert "genesis_global" in (link.get("target_ids") or [])
    after = link.get("after_job_ids") or []
    assert not after or all(isinstance(j, str) for j in after), (
        "link must not borrow unrelated open job ids without explicit user request"
    )


@pytest.mark.llm
def test_live_supervisor_raw_gist_then_link_dispatch_tasks():
    fields = {"paper": "https://arxiv.org/pdf/2610.38568"}
    graph = [{"id": "genesis_global", "title": "Genesis", "node_kind": "CONCEPT_M"}]
    utterance = (
        "Provide me with a high level summary of this paper and also get it connected "
        "to the Genesis node."
    )
    raw = _supervisor_decision(utterance, fields, graph_candidates=graph)
    _assert_gist_genesis_chain(raw, source_substr="2610.38568")


@pytest.mark.llm
def test_live_supervisor_raw_intradoc_then_link_dispatch_tasks():
    fields = {"paper": "https://arxiv.org/pdf/2610.38568"}
    graph = [{"id": "genesis_global", "title": "Genesis", "node_kind": "CONCEPT_M"}]
    utterance = "Do a deep read of this paper and also connect it to the Genesis node when done."
    raw = _supervisor_decision(utterance, fields, graph_candidates=graph)
    tasks = raw.get("dispatch_tasks") or []
    workers = [t.get("worker") for t in tasks]
    assert "intradoc" in workers and "link" in workers, raw


@pytest.mark.llm
def test_live_supervisor_raw_gist_genesis_while_other_paper_jobs_open():
    """Paper-3 regression: new gist+Genesis must not chain on another paper's intradoc/link."""
    fields = {"paper": "https://arxiv.org/pdf/2610.20951"}
    graph = [
        {"id": "genesis_global", "title": "Genesis", "node_kind": "CONCEPT_M"},
        {
            "id": "root_e3757005d8e5",
            "title": "The DAWN of World-Action Interactive Models",
            "node_kind": "ROOT",
        },
    ]
    session_state = {
        "active_jobs": [
            {
                "job_id": "job_b41a6a54d8ff",
                "worker": "intradoc",
                "status": "running",
                "label": "Paper 2 intradoc",
            },
            {
                "job_id": "job_ac82a4a05c39",
                "worker": "gist",
                "status": "running",
                "label": "Paper 3 gist",
            },
        ],
        "pending_jobs": [
            {
                "job_id": "job_21fef0531764",
                "worker": "link",
                "status": "pending",
                "blocked_by_job_ids": ["job_b41a6a54d8ff"],
            },
        ],
        "recent_jobs": [],
        "pending_approval_count": 0,
    }
    routing_memory = {
        "focus_root": {
            "id": "root_e3757005d8e5",
            "title": "DAWN",
            "node_kind": "ROOT",
        },
        "current_source": {
            "worker": "intradoc",
            "source_url": "https://arxiv.org/pdf/2610.38568",
            "root_id": "",
        },
    }
    utterance = (
        "Give me a high level summary of this third paper and connect it to the Genesis node."
    )
    raw = _supervisor_decision(
        utterance,
        fields,
        graph_candidates=graph,
        session_state=session_state,
        routing_memory=routing_memory,
    )
    _assert_gist_genesis_chain(raw, source_substr="2610.20951")
    link_rows = [t for t in raw.get("dispatch_tasks") or [] if t.get("worker") == "link"]
    after = link_rows[0].get("after_job_ids") or []
    assert "job_b41a6a54d8ff" not in after
    assert "job_21fef0531764" not in after


THREE_PAPER_TEXT = (
    "I've just attached links to 3 different papers. "
    "I'd like a broad high level summary of the first 2 papers and "
    "a detailed understanding of the 3rd paper."
)

THREE_PAPER_FIELDS = {
    "paper1": "https://arxiv.org/pdf/2605.11550",
    "paper2": "https://arxiv.org/pdf/2610.20951",
    "paper3": "https://arxiv.org/pdf/2610.38568",
}


@pytest.mark.llm
def test_live_supervisor_raw_three_paper_mixed_dispatch_tasks():
    raw = _supervisor_decision(THREE_PAPER_TEXT, THREE_PAPER_FIELDS, dock_turn=False)
    assert len(raw.get("dispatch_tasks") or []) == 3, raw
    workers = {t.get("worker") for t in raw["dispatch_tasks"]}
    assert workers == {"gist", "intradoc"}
    gist_count = sum(1 for t in raw["dispatch_tasks"] if t.get("worker") == "gist")
    assert gist_count == 2
    fields = {t.get("source_field") for t in raw["dispatch_tasks"]}
    assert fields == {"paper1", "paper2", "paper3"}
