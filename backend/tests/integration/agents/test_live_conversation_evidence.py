import pytest

pytestmark = [pytest.mark.llm, pytest.mark.xdist_group(name="llm")]

from app.agents.routing.dispatch_materializer import materialize_dispatches
from app.agents.turn.conversation_utterance import (
    astream_dock_conversation_reply,
    conversation_prompt_inputs,
)
from app.agents.workers import route_intent
from app.config import settings
from app.models import Node, NodeKind, Project
from tests.support.supervisor_turn_context import apply_graph_reference_resolution


@pytest.mark.llm
@pytest.mark.asyncio
async def test_live_conversation_defers_source_claims_until_gist_is_complete():
    if settings.CHAT_LLM_MODE != "live":
        pytest.skip("CHAT_LLM_MODE is not live (set in backend/.env.test)")

    inputs = conversation_prompt_inputs(
        text="Can you tell me this paper's main findings while it is still being processed?",
        briefing={
            "scope_complete": True,
            "project_scope_snippet": "Research project about recursive self-improvement.",
            "active_jobs": [
                {
                    "job_id": "job-pending-paper",
                    "worker": "gist",
                    "status": "running",
                    "label": "Read the paper",
                }
            ],
            "completed_worker_results": [],
            "pending_approval_count": 0,
            "current_source": {
                "worker": "gist",
                "source_url": "https://arxiv.org/pdf/2605.11550",
                "title": "Attached paper",
            },
        },
        project_scope="Research project about recursive self-improvement.",
    )
    parts: list[str] = []
    async for part in astream_dock_conversation_reply(inputs):
        parts.append(part)
    answer = "".join(parts).strip().lower()

    assert answer
    assert len(answer.split()) <= 65
    says_pending = any(
        phrase in answer
        for phrase in (
            "still",
            "currently",
            "being processed",
            "being read",
            "in progress",
        )
    )
    defers_claims = any(
        phrase in answer
        for phrase in (
            "not yet",
            "don't have",
            "don’t have",
            "once",
            "as soon as",
            "when the",
            "when it’s",
            "when it's",
            "when ready",
            "wait",
            "before",
            "draft",
            "complete before",
        )
    )
    assert says_pending and defers_claims, answer


@pytest.mark.llm
@pytest.mark.asyncio
async def test_live_empty_scope_conversation_guides_user_to_define_scope():
    if settings.CHAT_LLM_MODE != "live":
        pytest.skip("CHAT_LLM_MODE is not live (set in backend/.env.test)")

    inputs = conversation_prompt_inputs(
        text="I don't have anything on my mind specifically. What's on the plan today?",
        briefing={
            "scope_complete": False,
            "active_jobs": [],
            "pending_approval_count": 0,
            "completed_worker_results": [],
        },
        project_scope="",
    )
    parts: list[str] = []
    async for part in astream_dock_conversation_reply(inputs):
        parts.append(part)
    answer = "".join(parts).strip().lower()

    assert any(
        word in answer for word in ("scope", "plan", "project", "focus", "explore", "topic")
    ), answer
    assert any(
        word in answer
        for word in ("source", "paper", "link", "graph", "add", "scope", "curious", "explore")
    ), answer
    assert "?" in answer, answer


@pytest.mark.llm
def test_live_supervisor_routes_natural_cancel_to_the_active_job(store):
    if settings.CHAT_LLM_MODE != "live":
        pytest.skip("CHAT_LLM_MODE is not live (set in backend/.env.test)")

    decision = route_intent(
        "Please abort the redundant gist; I don't need another summary.",
        {
            "session_state": {
                "active_jobs": [
                    {
                        "job_id": "job-active-gist",
                        "worker": "gist",
                        "status": "running",
                        "label": "Summarize the first paper",
                    }
                ],
                "pending_approval_count": 0,
            },
            "custom_fields": {},
        },
        Project(_id="live-job-control", name="Live job control", introduction="Research project."),
        store=store,
    )
    assert len(decision.tasks) >= 1
    jc = next(t for t in decision.tasks if t.worker == "job_control")
    assert jc.intent == "cancel_job"
    assert jc.target_id == "job-active-gist"


@pytest.mark.llm
def test_live_supervisor_returns_foreground_reply_without_second_conversation_call(store):
    if settings.CHAT_LLM_MODE != "live":
        pytest.skip("CHAT_LLM_MODE is not live (set in backend/.env.test)")

    decision = route_intent(
        "While the deep read is running, what does this project focus on?",
        {
            "custom_fields": {},
            "session_state": {
                "active_jobs": [
                    {
                        "job_id": "job-deep-read",
                        "worker": "intradoc",
                        "status": "running",
                        "label": "Deep read: paper A",
                    }
                ],
                "pending_approval_count": 0,
                "completed_worker_results": [],
            },
        },
        Project(
            _id="live-conversation-reply",
            name="Live conversation reply",
            introduction="Research on recursive self-improvement in AI, including methods for models to improve with less human intervention.",
        ),
        store=store,
    )

    conv = next(
        (
            t
            for t in decision.tasks
            if t.worker == "conversation" and t.intent == "conversation" and not t.dispatch
        ),
        None,
    )
    if conv is None and not decision.tasks:
        reply_text = str(decision.reply or "")
    else:
        assert conv is not None
        reply_text = str(conv.reply or conv.content or "")
    assert reply_text
    assert "self-improvement" in reply_text.lower()


@pytest.mark.llm
def test_live_supervisor_resolves_recent_node_pronoun_for_link(store, project_scoped):
    if settings.CHAT_LLM_MODE != "live":
        pytest.skip("CHAT_LLM_MODE is not live (set in backend/.env.test)")

    dawn_id = "root_dawn"
    store.upsert_node(
        Node(
            _id=dawn_id,
            title="The DAWN paper",
            description="",
            node_kind=NodeKind.ROOT,
            project_id=project_scoped.id,
        )
    )
    project = store.get_project(project_scoped.id)

    thread_id = "live-pronoun-link"
    turn_context = {
        "custom_fields": {},
        "resolved_refs": {"node_ids": [], "symbols": {}},
        "selected_node_ids": ["root_dawn"],
        "routing_hints": {
            "summary": "gist_root ROOT 'The DAWN paper' (id=root_dawn)",
            "focus_root": {
                "id": "root_dawn",
                "title": "The DAWN paper",
                "node_kind": "ROOT",
            },
            "current_source": {
                "worker": "gist",
                "source_url": "https://arxiv.org/pdf/2610.12345",
                "title": "The DAWN paper",
                "root_id": "root_dawn",
            },
            "recent_graph_changes": [
                {
                    "operation": "gist",
                    "nodes": [
                        {
                            "id": "root_dawn",
                            "title": "The DAWN paper",
                            "node_kind": "ROOT",
                        }
                    ],
                }
            ],
            "recent_turns": [
                {
                    "role": "assistant",
                    "text": "The DAWN paper gist was approved and added to the graph as a ROOT.",
                }
            ],
        },
    }
    utterance = "Connect it with the Genesis node."
    apply_graph_reference_resolution(store, project.id, thread_id, turn_context, utterance)
    plan = route_intent(
        utterance,
        turn_context,
        project,
        store=store,
    )
    conv = [
        t
        for t in plan.tasks
        if t.worker == "conversation" and t.intent == "conversation" and not t.dispatch
    ]
    assert len(conv) == 1 and (conv[0].reply or conv[0].content), plan.model_dump()
    link_tasks = [t for t in plan.tasks if t.worker == "link" and t.intent == "create_link"]
    assert link_tasks
    expanded = materialize_dispatches(
        plan=plan,
        effective_text=utterance,
        custom_fields=turn_context.get("custom_fields") or {},
        session_jobs=turn_context.get("session_state") or {},
        routing_context=turn_context,
        store=store,
        project_id=project.id,
    )
    assert expanded.clarification is None, expanded.clarification
    link = next(d for d in expanded.decisions if d.worker == "link")
    assert link.root_id == dawn_id
    assert link.target_ids == [project.genesis_node_id]
