"""Live Supervisor output before materializer (no structural plan synthesis)."""

import pytest
from app.agents.routing.dispatch_materializer import materialize_dispatches
from app.agents.routing.supervisor_prep import plan_incomplete
from app.agents.routing.turn_dispatch import resolve_turn_route
from app.config import settings
from app.llm.schemas import SupervisorPlan
from app.models import Node, NodeKind
from tests.support.intradoc_paste import DOCK_INTRADOC_PASTE_UTTERANCE, DOCK_INTRADOC_RAW_TEXT
from tests.support.supervisor_turn_context import apply_graph_reference_resolution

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
    routing_hints: dict | None = None,
    selected_node_ids: list[str] | None = None,
) -> tuple[dict, dict]:
    _skip_unless_live()
    context = {
        "custom_fields": fields,
        "resolved_refs": {"node_ids": [], "symbols": {}},
        "selected_node_ids": list(selected_node_ids or []),
        "session_state": session_state
        or {
            "active_jobs": [],
            "recent_jobs": [],
            "pending_approval_count": 0,
        },
        "routing_hints": routing_hints or {},
        "project_scope_status": "committed",
    }
    apply_graph_reference_resolution(store, project_id, thread_id, context, utterance)
    decision, _ = resolve_turn_route(
        store=store,
        project_id=project_id,
        thread_id=thread_id,
        utterance=utterance,
        turn_context=context,
    )
    assert not plan_incomplete(decision, context), decision.model_dump()
    return decision.model_dump(), context


def _assert_gist_genesis_chain(
    raw: dict,
    *,
    source_substr: str,
    genesis_id: str,
    store,
    project_id: str,
    context: dict,
    utterance: str,
    fields: dict,
) -> None:
    tasks = raw.get("tasks") or []
    workers = [t.get("worker") for t in tasks]
    assert "gist" in workers and "link" in workers, raw
    gist_rows = [t for t in tasks if t.get("worker") == "gist"]
    link_rows = [t for t in tasks if t.get("worker") == "link"]
    assert len(gist_rows) >= 1 and len(link_rows) >= 1
    assert source_substr in str(gist_rows[0].get("source_reference") or "")
    plan_row = link_rows[0]
    assert plan_row.get("defer") is True
    assert plan_row.get("after_job_ids") or plan_row.get("after_affinity_keys")
    after = plan_row.get("after_job_ids") or []
    assert not after or all(isinstance(j, str) for j in after), (
        "link must not borrow unrelated open job ids without explicit user request"
    )
    expanded = materialize_dispatches(
        plan=SupervisorPlan.model_validate(raw),
        utterance=utterance,
        custom_fields=fields,
        session_jobs=(context.get("session_state") or {}),
        routing_context=context,
        store=store,
        project_id=project_id,
    )
    assert expanded.clarification is None, expanded.clarification
    link = next(d for d in expanded.decisions if d.worker == "link")
    assert genesis_id in (link.target_ids or []), link.model_dump()


@pytest.mark.llm
def test_live_supervisor_raw_gist_then_link_tasks(store, project_scoped):
    fields = {"paper": "https://arxiv.org/pdf/2610.38568"}
    utterance = (
        "Provide me with a high level summary of this paper and also get it connected "
        "to the Genesis node."
    )
    raw, context = _supervisor_decision(
        utterance, fields, store=store, project_id=project_scoped.id
    )
    _assert_gist_genesis_chain(
        raw,
        source_substr="2610.38568",
        genesis_id=project_scoped.genesis_node_id,
        store=store,
        project_id=project_scoped.id,
        context=context,
        utterance=utterance,
        fields=fields,
    )


@pytest.mark.llm
def test_live_supervisor_raw_named_explicit_link(store, project_scoped):
    """Anti-pattern: connect by naming ROOT + hub (no UI selection)."""
    from app.db import ToolContext
    from app.models import new_id
    from app.tools import gist

    pid = project_scoped.id
    ctx = ToolContext(project_id=pid, thread_id="named-link", store=store)
    root = gist.create_or_update_root_gist(ctx, title="R", gist="g")
    hub = Node(
        _id=new_id("hub"),
        title="Insight hub",
        description="",
        node_kind=NodeKind.CONCEPT_M,
        project_id=pid,
    )
    store.upsert_node(hub)
    utterance = "Connect R to Insight hub."
    fields: dict = {}
    raw, context = _supervisor_decision(
        utterance, fields, store=store, project_id=pid, thread_id="raw-named-link"
    )
    tasks = raw.get("tasks") or []
    link_rows = [
        t
        for t in tasks
        if t.get("worker") == "link" and t.get("intent") == "create_link" and t.get("dispatch")
    ]
    assert len(link_rows) == 1, raw
    row = link_rows[0]
    root_id = str(root["root_id"])
    assert str(row.get("root_id") or "") == root_id, raw
    targets = [str(x) for x in (row.get("target_ids") or [])]
    assert targets == [hub.id], raw
    assert root_id not in targets
    expanded = materialize_dispatches(
        plan=SupervisorPlan.model_validate(raw),
        utterance=utterance,
        custom_fields=fields,
        session_jobs=(context.get("session_state") or {}),
        routing_context=context,
        store=store,
        project_id=pid,
    )
    assert expanded.clarification is None, expanded.clarification


@pytest.mark.llm
def test_live_supervisor_raw_intradoc_paste_on_selected_root(store, project_scoped):
    """W3/W7: pasted raw_text on an existing ROOT → create_intradoc (not gist URL ask)."""
    root_id = "root_paste_w3"
    store.upsert_node(
        Node(
            _id=root_id,
            title="Paper",
            description="",
            node_kind=NodeKind.ROOT,
            project_id=project_scoped.id,
        )
    )
    fields = {"raw_text": DOCK_INTRADOC_RAW_TEXT}
    utterance = DOCK_INTRADOC_PASTE_UTTERANCE
    raw, context = _supervisor_decision(
        utterance,
        fields,
        store=store,
        project_id=project_scoped.id,
        selected_node_ids=[root_id],
    )
    _ = context
    tasks = raw.get("tasks") or []
    intradoc = [
        t
        for t in tasks
        if t.get("worker") == "intradoc"
        and t.get("intent") == "create_intradoc"
        and t.get("dispatch")
    ]
    assert len(intradoc) == 1, raw
    row = intradoc[0]
    assert str(row.get("root_id") or "") == root_id
    conv = [t for t in tasks if t.get("worker") == "conversation" and not t.get("dispatch")]
    assert len(conv) == 1 and (conv[0].get("reply") or conv[0].get("content")), raw


@pytest.mark.llm
def test_live_supervisor_raw_intradoc_then_link_tasks(store, project_scoped):
    fields = {"paper": "https://arxiv.org/pdf/2610.38568"}
    utterance = "Do a deep read of this paper and also connect it to the Genesis node when done."
    raw, _context = _supervisor_decision(
        utterance, fields, store=store, project_id=project_scoped.id
    )
    tasks = raw.get("tasks") or []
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
    routing_hints = {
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
    raw, context = _supervisor_decision(
        utterance,
        fields,
        store=store,
        project_id=project_scoped.id,
        session_state=session_state,
        routing_hints=routing_hints,
    )
    _assert_gist_genesis_chain(
        raw,
        source_substr="2610.20951",
        genesis_id=project_scoped.genesis_node_id,
        store=store,
        project_id=project_scoped.id,
        context=context,
        utterance=utterance,
        fields=fields,
    )
    link_rows = [t for t in raw.get("tasks") or [] if t.get("worker") == "link"]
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
def test_live_supervisor_raw_three_paper_mixed_tasks(store, project_scoped):
    raw, _context = _supervisor_decision(
        THREE_PAPER_TEXT, THREE_PAPER_FIELDS, store=store, project_id=project_scoped.id
    )
    ingest_rows = [
        t
        for t in raw.get("tasks") or []
        if t.get("dispatch") and t.get("worker") in {"gist", "intradoc"}
    ]
    assert len(ingest_rows) == 3, raw
    workers = {t.get("worker") for t in ingest_rows}
    assert workers == {"gist", "intradoc"}
    gist_count = sum(1 for t in ingest_rows if t.get("worker") == "gist")
    assert gist_count == 2
    fields = {t.get("source_field") for t in ingest_rows}
    assert fields == {"paper1", "paper2", "paper3"}
