"""Live Supervisor output before materializer (no structural plan synthesis)."""

import pytest
from app.agents.routing.context_preprocessor import graph_candidates_for_supervisor
from app.agents.routing.supervisor_routing_budget import plan_incomplete
from app.agents.routing.turn_dispatch import resolve_turn_route
from app.config import settings
from app.models import Node, NodeKind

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
    store,
    project_id: str,
    thread_id: str = "live-raw-supervisor",
    session_state: dict | None = None,
    routing_memory: dict | None = None,
) -> dict:
    _skip_unless_live()
    graph_candidates = graph_candidates_for_supervisor(store, project_id, limit=80)
    context = {
        "custom_fields": fields,
        "graph_candidates": graph_candidates,
        "session_state": session_state
        or {
            "active_jobs": [],
            "recent_jobs": [],
            "pending_approval_count": 0,
        },
        "routing_memory": routing_memory or {},
        "project_scope_status": "committed",
    }
    decision, _, _ = resolve_turn_route(
        store=store,
        project_id=project_id,
        thread_id=thread_id,
        text=utterance,
        context_json=context,
    )
    routing_context = context
    assert not plan_incomplete(decision, routing_context), decision.model_dump()
    return decision.model_dump()


def _assert_gist_genesis_chain(raw: dict, *, source_substr: str, genesis_id: str) -> None:
    tasks = raw.get("dispatch_tasks") or []
    workers = [t.get("worker") for t in tasks]
    assert "gist" in workers and "link" in workers, raw
    gist_rows = [t for t in tasks if t.get("worker") == "gist"]
    link_rows = [t for t in tasks if t.get("worker") == "link"]
    assert len(gist_rows) >= 1 and len(link_rows) >= 1
    assert source_substr in str(gist_rows[0].get("source_reference") or "")
    link = link_rows[0]
    assert link.get("defer") is True
    assert genesis_id in (link.get("target_ids") or [])
    assert link.get("after_job_ids") or link.get("after_affinity_keys")
    after = link.get("after_job_ids") or []
    assert not after or all(isinstance(j, str) for j in after), (
        "link must not borrow unrelated open job ids without explicit user request"
    )


@pytest.mark.llm
def test_live_supervisor_raw_gist_then_link_dispatch_tasks(store, project_scoped):
    fields = {"paper": "https://arxiv.org/pdf/2610.38568"}
    utterance = (
        "Provide me with a high level summary of this paper and also get it connected "
        "to the Genesis node."
    )
    raw = _supervisor_decision(utterance, fields, store=store, project_id=project_scoped.id)
    _assert_gist_genesis_chain(
        raw,
        source_substr="2610.38568",
        genesis_id=project_scoped.genesis_node_id,
    )


@pytest.mark.llm
def test_live_supervisor_raw_intradoc_then_link_dispatch_tasks(store, project_scoped):
    fields = {"paper": "https://arxiv.org/pdf/2610.38568"}
    utterance = "Do a deep read of this paper and also connect it to the Genesis node when done."
    raw = _supervisor_decision(utterance, fields, store=store, project_id=project_scoped.id)
    tasks = raw.get("dispatch_tasks") or []
    workers = [t.get("worker") for t in tasks]
    assert "intradoc" in workers and "link" in workers, raw


@pytest.mark.llm
def test_live_supervisor_raw_gist_genesis_while_other_paper_jobs_open(store, project_scoped):
    """Paper-3 regression: new gist+Genesis must not chain on another paper's intradoc/link."""
    dawn_id = "root_e3757005d8e5"
    store.upsert_node(
        Node(
            _id=dawn_id,
            title="The DAWN of World-Action Interactive Models",
            description="",
            node_kind=NodeKind.ROOT,
            project_id=project_scoped.id,
        )
    )
    fields = {"paper": "https://arxiv.org/pdf/2610.20951"}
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
            "id": dawn_id,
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
        store=store,
        project_id=project_scoped.id,
        session_state=session_state,
        routing_memory=routing_memory,
    )
    _assert_gist_genesis_chain(
        raw,
        source_substr="2610.20951",
        genesis_id=project_scoped.genesis_node_id,
    )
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
def test_live_supervisor_raw_three_paper_mixed_dispatch_tasks(store, project_scoped):
    raw = _supervisor_decision(
        THREE_PAPER_TEXT, THREE_PAPER_FIELDS, store=store, project_id=project_scoped.id
    )
    assert len(raw.get("dispatch_tasks") or []) == 3, raw
    workers = {t.get("worker") for t in raw["dispatch_tasks"]}
    assert workers == {"gist", "intradoc"}
    gist_count = sum(1 for t in raw["dispatch_tasks"] if t.get("worker") == "gist")
    assert gist_count == 2
    fields = {t.get("source_field") for t in raw["dispatch_tasks"]}
    assert fields == {"paper1", "paper2", "paper3"}
