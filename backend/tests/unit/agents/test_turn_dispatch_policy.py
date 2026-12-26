import asyncio
import threading

import pytest
from app.agents.routing.turn_dispatch import (
    needs_foreground_dispatch,
    normalize_link_decision,
    resolve_turn_route_async,
)
from app.llm.schemas import WorkerRoute


def _normalize_link(decision, context, *, store, project_id, utterance=None):
    kwargs = {"utterance": utterance} if utterance is not None else {}
    return normalize_link_decision(decision, context, store=store, project_id=project_id, **kwargs)


@pytest.mark.dock_turn_plane
@pytest.mark.parametrize(
    "decision,expected",
    [
        (WorkerRoute(worker="conversation", intent="conversation", dispatch=False), False),
        (WorkerRoute(worker="retrieval", intent="query_related", dispatch=True), True),
        (WorkerRoute(worker="intradoc", intent="create_intradoc", dispatch=True), True),
    ],
)
def test_needs_foreground_dispatch(decision, expected):
    assert needs_foreground_dispatch(decision) is expected


@pytest.mark.dock_turn_plane
def test_project_scope_dispatch_comes_from_supervisor_decision():
    proposal = WorkerRoute(worker="project_scope", intent="save_scope", dispatch=True)
    conversation = WorkerRoute(worker="project_scope", intent="save_scope", dispatch=False)
    assert needs_foreground_dispatch(proposal) is True
    assert needs_foreground_dispatch(conversation) is False


@pytest.mark.dock_turn_plane
def test_link_normalization_keeps_supervisor_root_and_removes_reversed_root_target(store, project):
    decision = WorkerRoute(
        worker="link",
        intent="create_link",
        dispatch=True,
        root_id="current-root",
        target_id="genesis",
        target_ids=["genesis"],
    )
    context = {
        "referenced_nodes": [
            {"id": "older-root", "title": "Older paper", "node_kind": "ROOT"},
            {"id": "current-root", "title": "Current paper", "node_kind": "ROOT"},
            {"id": "genesis", "title": "Genesis", "node_kind": "CONCEPT_M"},
        ],
        "resolved_refs": {
            "node_ids": ["older-root", "current-root", "genesis"],
        },
        "routing_hints": {
            "current_source": {"worker": "gist", "root_id": "current-root"},
        },
    }

    resolved = _normalize_link(decision, context, store=store, project_id=project.id)

    assert resolved.worker == "link"
    assert resolved.root_id == "current-root"
    assert resolved.target_ids == ["genesis"]
    assert "older-root" not in (resolved.target_ids or [])


@pytest.mark.dock_turn_plane
def test_link_normalization_clarifies_when_multiple_roots_have_no_current_source(store, project):
    decision = WorkerRoute(
        worker="link",
        intent="create_link",
        dispatch=True,
        target_id="genesis",
    )
    context = {
        "referenced_nodes": [
            {"id": "root-a", "title": "Paper A", "node_kind": "ROOT"},
            {"id": "root-b", "title": "Paper B", "node_kind": "ROOT"},
            {"id": "genesis", "title": "Genesis", "node_kind": "CONCEPT_M"},
        ],
        "resolved_refs": {"node_ids": ["root-a", "root-b", "genesis"]},
        "routing_hints": {},
    }

    resolved = _normalize_link(decision, context, store=store, project_id=project.id)

    assert resolved.worker == "conversation"
    assert resolved.dispatch is False
    assert resolved.source_error == "link_resolution"
    assert "Paper A" in (resolved.content or "")
    assert "Paper B" in (resolved.content or "")


@pytest.mark.dock_turn_plane
def test_link_does_not_fall_back_to_an_older_root_for_unrooted_current_source(store, project):
    decision = WorkerRoute(
        worker="link",
        intent="create_link",
        dispatch=True,
        target_id="genesis",
    )
    context = {
        "referenced_nodes": [
            {"id": "genesis", "title": "Genesis", "node_kind": "CONCEPT_M"},
        ],
        "resolved_refs": {"node_ids": ["genesis"]},
        "routing_hints": {
            "focus_root": {"id": "older-root", "title": "Older paper", "node_kind": "ROOT"},
            "current_source": {
                "worker": "intradoc",
                "title": "New paper",
                "source_url": "https://example.test/new-paper.pdf",
                "root_id": "",
            },
        },
    }

    resolved = _normalize_link(decision, context, store=store, project_id=project.id)

    assert resolved.worker == "conversation"
    assert resolved.dispatch is False
    assert resolved.source_error == "link_resolution"
    assert "Older paper" not in (resolved.content or "")
    assert "does not have a ROOT" in (resolved.content or "")


@pytest.mark.dock_turn_plane
def test_link_defers_root_resolution_when_blocked_after_running_gist(store, project):
    """Follow-up link while gist runs: after_job_ids, no paper ROOT yet."""
    gist_job_id = "job_b653b88ba179"
    decision = WorkerRoute(
        worker="link",
        intent="create_link",
        dispatch=True,
        source_field="paper",
        source_reference="https://arxiv.org/pdf/2610.38568",
        root_id="genesis_global",
        target_ids=["genesis_global"],
        after_job_ids=[gist_job_id],
    )
    context = {
        "referenced_nodes": [
            {"id": "genesis_global", "title": "Genesis", "node_kind": "CONCEPT_M"},
        ],
        "resolved_refs": {"node_ids": ["genesis_global"]},
        "routing_hints": {
            "current_source": {
                "worker": "gist",
                "source_url": "https://arxiv.org/pdf/2610.38568",
                "title": "A-RSI",
                "root_id": "",
            },
        },
    }

    resolved = _normalize_link(decision, context, store=store, project_id=project.id)

    assert resolved.worker == "link"
    assert resolved.dispatch is True
    assert resolved.root_id is None
    assert resolved.target_ids == ["genesis_global"]
    assert resolved.after_job_ids == [gist_job_id]


@pytest.mark.dock_turn_plane
def test_link_explicit_dawn_while_other_gist_unrooted_current_source(store, project):
    """E2E mirror: supervisor swap while gist for another paper is in flight."""
    decision = WorkerRoute(
        worker="link",
        intent="create_link",
        dispatch=True,
        root_id="root_dawn",
        target_id="genesis_global",
        target_ids=["genesis_global"],
    )
    context = {
        "referenced_nodes": [
            {"id": "genesis_global", "title": "Genesis", "node_kind": "CONCEPT_M"},
            {
                "id": "root_dawn",
                "title": "The DAWN of World-Action Interactive Models",
                "node_kind": "ROOT",
            },
        ],
        "resolved_refs": {"node_ids": ["genesis_global", "root_dawn"]},
        "routing_hints": {
            "focus_root": {
                "id": "root_dawn",
                "title": "The DAWN of World-Action Interactive Models",
                "node_kind": "ROOT",
                "source_uri": "https://arxiv.org/pdf/2605.11550",
            },
            "current_source": {
                "worker": "gist",
                "source_url": "https://arxiv.org/pdf/2610.20951",
                "title": "",
                "root_id": "",
            },
        },
    }

    resolved = _normalize_link(decision, context, store=store, project_id=project.id)

    assert resolved.worker == "link"
    assert resolved.root_id == "root_dawn"
    assert resolved.target_ids == ["genesis_global"]


@pytest.mark.dock_turn_plane
def test_link_utterance_title_match_single_root(store, project):
    decision = WorkerRoute(
        worker="link",
        intent="create_link",
        dispatch=True,
        target_id="genesis_global",
    )
    context = {
        "referenced_nodes": [
            {"id": "genesis_global", "title": "Genesis", "node_kind": "CONCEPT_M"},
            {
                "id": "root_dawn",
                "title": "The DAWN of World-Action Interactive Models",
                "node_kind": "ROOT",
            },
            {
                "id": "root_lev",
                "title": "LEV: Thinking Fast and Deep",
                "node_kind": "ROOT",
            },
        ],
        "resolved_refs": {
            "node_ids": ["genesis_global", "root_dawn", "root_lev"],
        },
        "routing_hints": {
            "current_source": {
                "worker": "gist",
                "source_url": "https://arxiv.org/pdf/2610.20951",
                "title": "LEV",
                "root_id": "",
            },
        },
    }

    resolved = _normalize_link(
        decision.model_copy(update={"root_id": "root_dawn"}),
        context,
        store=store,
        project_id=project.id,
        utterance="Connect the dawn root node to the genesis node.",
    )

    assert resolved.worker == "link"
    assert resolved.root_id == "root_dawn"
    assert resolved.target_ids == ["genesis_global"]


@pytest.mark.dock_turn_plane
@pytest.mark.asyncio
async def test_dock_turn_supervisor_call_does_not_block_event_loop(monkeypatch):
    from app.agents.routing import turn_dispatch

    started = threading.Event()
    release = threading.Event()

    def slow_route(**_kwargs):
        started.set()
        assert release.wait(timeout=2)
        return (
            WorkerRoute(worker="conversation", intent="conversation", dispatch=False),
            "hi",
            False,
        )

    monkeypatch.setattr(turn_dispatch, "resolve_turn_route", slow_route)
    task = asyncio.create_task(resolve_turn_route_async())
    assert await asyncio.to_thread(started.wait, 1)

    heartbeat = asyncio.Event()
    asyncio.get_running_loop().call_soon(heartbeat.set)
    await asyncio.wait_for(heartbeat.wait(), timeout=0.1)
    release.set()
    await task
