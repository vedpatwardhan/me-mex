"""Live Supervisor regressions for multi-job dispatch_tasks chaining."""

import pytest
from app.agents.workers import route_intent
from app.config import settings
from app.models import Project

pytestmark = [pytest.mark.live_llm, pytest.mark.xdist_group(name="live_llm")]


def _skip_unless_live():
    if settings.CHAT_LLM_MODE != "live":
        pytest.skip("CHAT_LLM_MODE is not live (set in backend/.env.test)")
    if not settings.colab_inference_configured:
        pytest.skip("COLAB_INFERENCE_BASE_URL is not set in backend/.env.test")


def _route(utterance: str, fields: dict, graph_candidates: list) -> dict:
    _skip_unless_live()
    project = Project(
        _id="live-chain",
        name="chain",
        introduction="Robotics research on graph-grounded papers.",
    )
    context = {
        "dock_turn": True,
        "custom_fields": fields,
        "graph_candidates": graph_candidates,
        "session_state": {
            "active_jobs": [],
            "recent_jobs": [],
            "pending_approval_count": 0,
        },
        "project_scope_status": "committed",
        "routing_binding_hints": {"crowded_hub_rows": [], "url_field_rows": [], "job_rows": []},
    }
    decision = route_intent(utterance, context, project)
    return decision.model_dump()


def test_live_supervisor_gist_then_link_dispatch_tasks():
    fields = {"paper": "https://arxiv.org/pdf/2610.38568"}
    graph = [{"id": "genesis_global", "title": "Genesis", "node_kind": "CONCEPT_M"}]
    utterance = (
        "Provide me with a high level summary of this paper and also get it connected "
        "to the Genesis node."
    )
    raw = _route(utterance, fields, graph)
    tasks = raw.get("dispatch_tasks") or []
    workers = [t.get("worker") for t in tasks]
    assert "gist" in workers and "link" in workers, raw


def test_live_supervisor_intradoc_then_link_dispatch_tasks():
    fields = {"paper": "https://arxiv.org/pdf/2610.38568"}
    graph = [{"id": "genesis_global", "title": "Genesis", "node_kind": "CONCEPT_M"}]
    utterance = "Do a deep read of this paper and also connect it to the Genesis node when done."
    raw = _route(utterance, fields, graph)
    tasks = raw.get("dispatch_tasks") or []
    workers = [t.get("worker") for t in tasks]
    assert "intradoc" in workers and "link" in workers, raw
