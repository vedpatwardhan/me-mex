"""Proactive Supervisor turn when a background job reaches terminal status."""

from __future__ import annotations

import asyncio
import logging
import threading
from typing import Any

from app.agents.session.session_events import publish_session_event
from app.agents.session.session_plane import append_transcript_turn
from app.agents.turn.graph import dispatch_tasks, invoke_turn_graph
from app.agents.turn.journal import begin_turn_journal, commit_turn_journal, new_turn_id
from app.agents.turn.speak import astream_conversation_reply
from app.db import get_store

_log = logging.getLogger("memex.v2.completion_turn")

_COMPLETION_STATUSES = frozenset({"done", "error", "awaiting_approval", "cancelled"})


def worker_completion_payload(
    job: dict[str, Any],
    worker_output: dict[str, Any],
) -> dict[str, Any]:
    """Serialize job terminal state for Supervisor ``planning_contract``."""
    return {
        "job_id": job.get("job_id"),
        "worker": job.get("worker") or job.get("kind"),
        "status": job.get("status"),
        "error": bool(worker_output.get("error")),
        "source_error": worker_output.get("source_error"),
        "graph_write": bool(worker_output.get("graph_write")),
        "reply_snippet": str(worker_output.get("reply") or "")[:400],
        "parent_turn_id": job.get("parent_turn_id") or job.get("turn_id"),
        "awaiting_approval": job.get("status") == "awaiting_approval",
    }


def should_schedule_completion_turn(job: dict[str, Any]) -> bool:
    return str(job.get("status") or "") in _COMPLETION_STATUSES


async def astream_completion_turn(
    *,
    project_id: str,
    thread_id: str,
    job: dict[str, Any],
    worker_output: dict[str, Any],
) -> None:
    """Run completion Supervisor + Conversation; publish proactive SSE tokens."""
    turn_id = new_turn_id()
    begin_turn_journal(thread_id, turn_id)
    completion = worker_completion_payload(job, worker_output)
    context_json = {
        "turn_kind": "worker_completion",
        "worker_completion": completion,
        "turn_id": turn_id,
    }
    project = get_store().get_project(project_id)
    turn_state = await asyncio.to_thread(
        invoke_turn_graph,
        text="",
        context_json=context_json,
        project_id=project_id,
        thread_id=thread_id,
        turn_id=turn_id,
    )
    turn_context = turn_state.get("turn_context") or {}
    briefing = dict(
        turn_state.get("session_briefing") or turn_context.get("session_briefing") or {}
    )
    scope = project.introduction or ""
    merged_fields = turn_context.get("custom_fields") or {}
    tokens: list[str] = []
    publish_session_event(
        thread_id,
        {
            "type": "completion_turn_start",
            "turn_id": turn_id,
            "job_id": job.get("job_id"),
            "source": "proactive",
        },
    )
    async for ev in astream_conversation_reply(
        turn_state=turn_state,
        text="",
        briefing=briefing,
        project_scope=scope,
        user_fields=merged_fields,
        turn_context=turn_context,
        thread_id=thread_id,
        tokens=tokens,
    ):
        if ev.get("type") == "token":
            publish_session_event(
                thread_id,
                {
                    "type": "completion_token",
                    "turn_id": turn_id,
                    "content": ev.get("content"),
                    "source": "proactive",
                    "job_id": job.get("job_id"),
                },
            )
    if not turn_state.get("clarify"):
        turn_state = await asyncio.to_thread(dispatch_tasks, turn_state)
    reply = "".join(tokens)
    if reply.strip():
        append_transcript_turn(thread_id, role="assistant", text=reply)
        publish_session_event(
            thread_id,
            {
                "type": "assistant_followup",
                "job_id": job.get("job_id"),
                "turn_id": turn_id,
                "text": reply,
                "source": "proactive",
            },
        )
    commit_turn_journal(
        thread_id,
        turn_id,
        user_text="",
        assistant_text=reply,
        persisted_custom_fields=None,
    )
    publish_session_event(
        thread_id,
        {
            "type": "completion_turn_end",
            "turn_id": turn_id,
            "job_id": job.get("job_id"),
            "source": "proactive",
        },
    )
    _log.info(
        "completion_turn_done thread_id=%s job_id=%s turn_id=%s",
        thread_id,
        job.get("job_id"),
        turn_id,
    )


def schedule_completion_turn(
    *,
    project_id: str,
    thread_id: str,
    job: dict[str, Any],
    worker_output: dict[str, Any],
) -> None:
    """Fire-and-forget completion turn (terminal jobs only; not on job create)."""
    if not should_schedule_completion_turn(job):
        return

    def _run() -> None:
        try:
            asyncio.run(
                astream_completion_turn(
                    project_id=project_id,
                    thread_id=thread_id,
                    job=dict(job),
                    worker_output=dict(worker_output),
                )
            )
        except Exception:  # noqa: BLE001
            _log.exception("completion_turn_failed job_id=%s", job.get("job_id"))

    threading.Thread(target=_run, daemon=True, name="completion-turn").start()
