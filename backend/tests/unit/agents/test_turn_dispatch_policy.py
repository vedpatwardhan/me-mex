import asyncio
import threading

import pytest
from app.agents.routing.turn_dispatch import needs_foreground_dispatch, resolve_turn_route_async
from app.llm.schemas import SupervisorPlan, WorkerRoute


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
@pytest.mark.asyncio
async def test_dock_turn_supervisor_call_does_not_block_event_loop(monkeypatch):
    from app.agents.routing import turn_dispatch

    started = threading.Event()
    release = threading.Event()

    def slow_route(**_kwargs):
        started.set()
        assert release.wait(timeout=2)
        return (SupervisorPlan(reply="ok", tasks=[]), "hi", False)

    monkeypatch.setattr(turn_dispatch, "resolve_turn_route", slow_route)
    task = asyncio.create_task(resolve_turn_route_async())
    assert await asyncio.to_thread(started.wait, 1)

    heartbeat = asyncio.Event()
    asyncio.get_running_loop().call_soon(heartbeat.set)
    await asyncio.wait_for(heartbeat.wait(), timeout=0.1)
    release.set()
    await task
