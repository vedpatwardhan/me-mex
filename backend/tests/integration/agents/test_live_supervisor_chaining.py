"""Live end-to-end route_intent (Supervisor + protocol only; no plan synthesis)."""

import pytest
from app.agents.routing.turn_dispatch import resolve_turn_route
from app.config import settings
from tests.support.supervisor_turn_context import apply_graph_reference_resolution

pytestmark = [pytest.mark.llm, pytest.mark.xdist_group(name="llm")]


def _skip_unless_live():
    if settings.CHAT_LLM_MODE != "live":
        pytest.skip("CHAT_LLM_MODE is not live (set in backend/.env.test)")
    if not settings.colab_inference_configured:
        pytest.skip("COLAB_INFERENCE_BASE_URL is not set in backend/.env.test")


def _route(utterance: str, fields: dict, *, store, project_id: str) -> dict:
    _skip_unless_live()
    thread_id = "live-chain"
    turn_context = {
        "custom_fields": fields,
        "resolved_refs": {"node_ids": [], "symbols": {}},
        "session_state": {
            "active_jobs": [],
            "recent_jobs": [],
            "pending_approval_count": 0,
        },
        "project_scope_status": "committed",
    }
    apply_graph_reference_resolution(store, project_id, thread_id, turn_context, utterance)
    decision, _, _ = resolve_turn_route(
        store=store,
        project_id=project_id,
        thread_id=thread_id,
        effective=utterance,
        turn_context=turn_context,
    )
    return decision.model_dump()


def test_live_route_intent_gist_then_link_tasks(store, project_scoped):
    fields = {"paper": "https://arxiv.org/pdf/2610.38568"}
    utterance = (
        "Provide me with a high level summary of this paper and also get it connected "
        "to the Genesis node."
    )
    raw = _route(utterance, fields, store=store, project_id=project_scoped.id)
    tasks = raw.get("tasks") or []
    workers = [t.get("worker") for t in tasks]
    assert "gist" in workers and "link" in workers, raw


def test_live_route_intent_intradoc_then_link_tasks(store, project_scoped):
    fields = {"paper": "https://arxiv.org/pdf/2610.38568"}
    utterance = "Do a deep read of this paper and also connect it to the Genesis node when done."
    raw = _route(utterance, fields, store=store, project_id=project_scoped.id)
    tasks = raw.get("tasks") or []
    workers = [t.get("worker") for t in tasks]
    assert "intradoc" in workers and "link" in workers, raw
