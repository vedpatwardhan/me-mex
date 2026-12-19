"""Conversation layer after dock LangGraph completes (not part of the graph)."""

from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Any

from app.agents import job_runtime
from app.agents.conversation_utterance import (
    UtteranceIntent,
    astream_conversation_utterance,
    astream_dock_conversation_reply,
    build_multi_utterance_turn,
    conversation_prompt_inputs,
    segments_coalesce_compatible,
)
from app.agents.supervisor_routing_budget import plan_incomplete, should_append_supervisor_reply
from app.llm.schemas import WorkerRoute

_OPEN_JOB_STATUSES = frozenset({"running", "paused", "pending", "awaiting_approval"})


def _job_status_utterance_facts(
    decision: WorkerRoute,
    *,
    thread_id: str,
    briefing: dict[str, Any],
) -> dict[str, Any]:
    jobs = job_runtime.list_jobs(thread_id)
    target_id = str(decision.target_id or "") if decision.target_id else ""
    job: dict[str, Any] | None = None
    if target_id:
        job = next((row for row in jobs if str(row.get("job_id")) == target_id), None)
    if not job:
        open_rows = [row for row in jobs if row.get("status") in _OPEN_JOB_STATUSES]
        if len(open_rows) == 1:
            job = open_rows[0]
    if not job:
        active = briefing.get("active_jobs") or []
        if len(active) == 1:
            aid = str(active[0].get("job_id") or "")
            job = next((row for row in jobs if str(row.get("job_id")) == aid), None) or dict(
                active[0]
            )
    if not job:
        return {"status_check_only": True}
    return {
        "job_id": job.get("job_id"),
        "worker": job.get("worker"),
        "job_status": job.get("status"),
        "label": job.get("label"),
        "status_check_only": True,
    }


def _intent_from_name(name: str) -> UtteranceIntent:
    return UtteranceIntent(name)


async def astream_post_graph_reply(
    *,
    turn_state: dict[str, Any],
    text: str,
    briefing: dict[str, Any],
    project_scope: str,
    user_fields: dict[str, Any],
    routing_context: dict[str, Any],
    thread_id: str,
    tokens: list[str],
) -> AsyncIterator[dict[str, Any]]:
    """Stream one user-facing reply from graph ``speak_plan`` or ``clarify``."""
    clarify = turn_state.get("clarify")
    decision = WorkerRoute.model_validate(turn_state.get("supervisor_decision") or {})
    effective_text = str(turn_state.get("effective_text") or text)
    user_message = effective_text or text

    if clarify:
        async for ev in _stream_clarification(
            user_message=user_message,
            briefing=briefing,
            project_scope=project_scope,
            user_fields=user_fields,
            clarify=clarify,
            tokens=tokens,
        ):
            yield ev
        return

    scratch_results = list(turn_state.get("scratch_results") or [])
    if scratch_results:
        scratch_reply = str(scratch_results[-1].get("reply") or "").strip()
        if scratch_reply:
            async for ev in _stream_text_chunks(scratch_reply, tokens=tokens):
                yield ev
            return

    speak_plan = dict(turn_state.get("speak_plan") or {})
    mode = speak_plan.get("mode") or "normal_turn"
    had_executable = bool(speak_plan.get("had_executable"))

    if mode == "supervisor_reply" and decision.reply:
        async for ev in _stream_text_chunks(str(decision.reply), tokens=tokens):
            yield ev
        return

    if mode == "job_status":
        status_facts = _job_status_utterance_facts(
            decision,
            thread_id=thread_id,
            briefing=briefing,
        )
        async for ev in _stream_utterance_simple(
            intent=UtteranceIntent.JOB_STATUS,
            user_message=user_message,
            briefing=briefing,
            project_scope=project_scope,
            user_fields=user_fields,
            utterance_facts=status_facts,
            tokens=tokens,
        ):
            yield ev
        return

    if mode in ("segments", "supervisor_supplement"):
        raw_segments = list(speak_plan.get("segments") or [])
        segments: list[tuple[UtteranceIntent, dict[str, Any]]] = [
            (_intent_from_name(s["intent"]), dict(s.get("facts") or {})) for s in raw_segments
        ]
        if mode == "supervisor_supplement" and should_append_supervisor_reply(
            decision, had_executable_tasks=True
        ):
            segments = [(UtteranceIntent.NORMAL_TURN, {"supervisor_supplement": True})]
        supplement = should_append_supervisor_reply(decision, had_executable_tasks=had_executable)
        supervisor_context = str(decision.reply) if supplement and decision.reply else None
        if supplement and mode == "segments":
            segments = [
                *segments,
                (UtteranceIntent.NORMAL_TURN, {"supervisor_supplement": True}),
            ]
        async for ev in _stream_coalesced(
            segments=segments,
            user_message=user_message,
            briefing=briefing,
            project_scope=project_scope,
            user_fields=user_fields,
            supervisor_context=supervisor_context,
            tokens=tokens,
        ):
            yield ev
        return

    if (
        decision.reply
        and speak_plan.get("conversation_only")
        and not plan_incomplete(decision, routing_context)
    ):
        async for ev in _stream_text_chunks(str(decision.reply), tokens=tokens):
            yield ev
        return

    inp = conversation_prompt_inputs(
        text=text,
        briefing=briefing,
        project_scope=project_scope,
        user_fields=user_fields,
    )
    async for piece in astream_dock_conversation_reply(inp):
        tokens.append(piece)
        yield {"type": "token", "content": piece, "source": "conversation"}


async def _stream_text_chunks(
    msg: str,
    *,
    tokens: list[str],
) -> AsyncIterator[dict[str, Any]]:
    for i in range(0, len(msg), 32):
        piece = msg[i : i + 32]
        tokens.append(piece)
        yield {"type": "token", "content": piece, "source": "conversation"}


async def _stream_clarification(
    *,
    user_message: str,
    briefing: dict[str, Any],
    project_scope: str,
    user_fields: dict[str, Any],
    clarify: dict[str, Any],
    tokens: list[str],
) -> AsyncIterator[dict[str, Any]]:
    from app.agents.conversation_turn import _stream_utterance

    async for ev in _stream_utterance(
        intent=UtteranceIntent.CLARIFICATION,
        user_message=user_message,
        briefing=briefing,
        project_scope=project_scope,
        user_fields=user_fields,
        utterance_facts={
            "error_code": clarify.get("error_code"),
            "detail": clarify.get("detail") or {},
        },
        tokens=tokens,
    ):
        yield ev


async def _stream_utterance_simple(
    *,
    intent: UtteranceIntent,
    user_message: str,
    briefing: dict[str, Any],
    project_scope: str,
    user_fields: dict[str, Any],
    utterance_facts: dict[str, Any],
    tokens: list[str],
) -> AsyncIterator[dict[str, Any]]:
    from app.agents.conversation_turn import _stream_utterance

    async for ev in _stream_utterance(
        intent=intent,
        user_message=user_message,
        briefing=briefing,
        project_scope=project_scope,
        user_fields=user_fields,
        utterance_facts=utterance_facts,
        tokens=tokens,
    ):
        yield ev


async def _stream_coalesced(
    *,
    segments: list[tuple[UtteranceIntent, dict[str, Any]]],
    user_message: str,
    briefing: dict[str, Any],
    project_scope: str,
    user_fields: dict[str, Any],
    supervisor_context: str | None,
    tokens: list[str],
) -> AsyncIterator[dict[str, Any]]:
    from app.agents.conversation_turn import _stream_utterance

    intents = [s[0] for s in segments]
    if not segments_coalesce_compatible(intents):
        for intent, facts in segments:
            async for ev in _stream_utterance(
                intent=intent,
                user_message=user_message,
                briefing=briefing,
                project_scope=project_scope,
                user_fields=user_fields,
                utterance_facts=facts,
                tokens=tokens,
            ):
                yield ev
        return

    inp = build_multi_utterance_turn(
        user_message=user_message,
        briefing=briefing,
        project_scope=project_scope,
        user_fields=user_fields,
        segments=segments,
        supervisor_context=supervisor_context,
    )
    guard_intent = next(
        (
            i
            for i in intents
            if i
            in (
                UtteranceIntent.DISPATCH_INTERIM,
                UtteranceIntent.MULTI_DISPATCH_INTERIM,
            )
        ),
        segments[-1][0],
    )
    async for piece in astream_conversation_utterance(inp, intent=guard_intent):
        tokens.append(piece)
        yield {"type": "token", "content": piece, "source": "conversation"}
