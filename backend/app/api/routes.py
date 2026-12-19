"""HTTP API routes for workspace graph CRUD, dock conversation, and agent control."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Annotated, Any, Literal

from fastapi import APIRouter, File, HTTPException, Query, UploadFile
from fastapi.responses import StreamingResponse
from pydantic import BaseModel

from app.agents import job_runtime
from app.agents.conversation_turn import astream_conversation_turn
from app.agents.graph import get_compiled_graph, resume_approval
from app.agents.session_events import format_sse, subscribe_session_events
from app.agents.session_plane import build_session_briefing, list_job_history
from app.agents.turn_journal import list_turn_journal, register_abort, revert_turn
from app.db import ToolContext, get_store
from app.models import (
    AgentResumeRequest,
    AgentTurnRequest,
    NodeKind,
    TurnAbortRequest,
    TurnRevertRequest,
)
from app.services import local_stt
from app.services.checkpoints import JsonCheckpointStore
from app.tools import dock as dock_tools
from app.tools import reorg as reorg_tools

router = APIRouter(prefix="/api", tags=["api"])
_checkpoints = JsonCheckpointStore()


def _ts_iso(ts: float) -> str:
    """Convert a Unix timestamp to an ISO-8601 UTC string for API responses.

    Args:
        ts: Seconds since epoch (float).

    Returns:
        ISO-formatted datetime string with UTC offset.
    """
    return datetime.fromtimestamp(ts, tz=UTC).isoformat()


def _project_to_workspace(doc: dict) -> dict:
    """Map a Mongo project document to the frontend workspace list shape.

    Args:
        doc: Raw project document from ``get_store().list_projects()``.

    Returns:
        Dict with ``id``, ``name``, ``description``, graph id lists, and ``created_at``.
    """
    ts = doc.get("created_at", 0)
    return {
        "id": doc["_id"],
        "name": doc.get("name", ""),
        "description": doc.get("introduction") or doc.get("description", ""),
        "node_ids": doc.get("node_ids") or [],
        "edge_ids": doc.get("edge_ids") or [],
        "created_at": _ts_iso(ts) if ts else datetime.now(tz=UTC).isoformat(),
    }


def _node_to_frontend(n) -> dict:
    """Serialize a domain ``Node`` for canvas rendering (types, immutability, ISO timestamps).

    Args:
        n: ``Node`` model instance from the graph store.

    Returns:
        Dict compatible with the workspace graph UI.
    """
    d = n.model_dump(by_alias=True)
    d["id"] = n.id
    d["node_type"] = "ROOT" if n.node_kind == NodeKind.ROOT else "concept"
    d["project_ids"] = [n.project_id]
    d["created_at"] = _ts_iso(n.created_at)
    d["updated_at"] = _ts_iso(n.updated_at)
    if n.node_kind == NodeKind.CONCEPT_I:
        d["is_immutable"] = True
    return d


def _edge_to_frontend(e) -> dict:
    """Serialize a domain ``Edge`` for canvas rendering with frontend field aliases.

    Args:
        e: ``Edge`` model instance from the graph store.

    Returns:
        Dict with ``source``/``target`` and ``source_node_id``/``target_node_id`` keys.
    """
    return {
        "id": e.id,
        "source": e.source_id,
        "target": e.target_id,
        "source_node_id": e.source_id,
        "target_node_id": e.target_id,
        "weight": 1.0,
        "project_ids": [e.project_id],
        "created_at": _ts_iso(e.created_at),
    }


@router.get("/projects")
def list_projects():
    """GET /api/projects — list workspaces for the project picker.

    Returns:
        List of workspace-shaped project dicts from ``get_store().list_projects()``.
    """
    store = get_store()
    return [_project_to_workspace(doc) for doc in store.list_projects()]


@router.get("/graph")
def get_project_graph(project_id: str = Query(..., min_length=1)):
    """GET /api/graph — full node and edge payloads for one project canvas.

    Args:
        project_id: Active project identifier (query param).

    Returns:
        ``{"nodes": [...], "edges": [...]}`` in frontend graph format.
    """
    store = get_store()
    nodes = [_node_to_frontend(n) for n in store.list_nodes(project_id)]
    edges = [_edge_to_frontend(e) for e in store.list_edges(project_id)]
    return {"nodes": nodes, "edges": edges}


@router.post("/projects")
def create_project(name: str = Query(..., min_length=1)):
    """POST /api/projects — create a project with genesis ROOT node.

    Args:
        name: Display name (query param).

    Returns:
        ``project_id``, ``name``, and ``genesis_node_id`` from ``store.create_project``.
    """
    store = get_store()
    project = store.create_project(name=name)
    return {
        "project_id": project.id,
        "name": project.name,
        "genesis_node_id": project.genesis_node_id,
    }


@router.get("/projects/{project_id}/nodes")
def list_project_nodes(project_id: str):
    """GET /api/projects/{project_id}/nodes — raw node models for a project.

    Args:
        project_id: Path segment project id.

    Returns:
        ``{"nodes": [...]}`` with Pydantic ``model_dump(by_alias=True)`` per node.
    """
    store = get_store()
    nodes = store.list_nodes(project_id)
    return {"nodes": [n.model_dump(by_alias=True) for n in nodes]}


@router.get("/graph/nodes/{node_id}")
def get_node(node_id: str):
    """GET /api/graph/nodes/{node_id} — fetch one node by id.

    Args:
        node_id: Graph node ``_id``.

    Returns:
        Node document (alias fields).

    Raises:
        HTTPException: 404 when the node is missing.
    """
    store = get_store()
    try:
        n = store.get_node(node_id)
    except Exception as e:
        raise HTTPException(404, str(e)) from e
    return n.model_dump(by_alias=True)


@router.get("/projects/{project_id}")
def get_project(project_id: str):
    """GET /api/projects/{project_id} — fetch project metadata.

    Args:
        project_id: Project ``_id``.

    Returns:
        Project ``model_dump(by_alias=True)``.

    Raises:
        HTTPException: 404 when the project is missing.
    """
    store = get_store()
    try:
        p = store.get_project(project_id)
    except Exception as e:
        raise HTTPException(404, str(e)) from e
    return p.model_dump(by_alias=True)


@router.get("/agent/session/briefing")
def session_briefing(
    project_id: str = Query(..., min_length=1),
    thread_id: str = Query(..., min_length=1),
):
    """GET /api/agent/session/briefing — dock context snapshot for a thread.

    Args:
        project_id: Active project for graph and job scope.
        thread_id: LangGraph / session thread id.

    Returns:
        Briefing payload from ``build_session_briefing``.
    """
    return build_session_briefing(project_id=project_id, thread_id=thread_id)


@router.get("/agent/session/events")
async def session_events(
    project_id: str = Query(..., min_length=1),
    thread_id: str = Query(..., min_length=1),
):
    """GET /api/agent/session/events — SSE stream of session-plane activity for the dock.

    Query params ``project_id`` and ``thread_id`` scope the subscription. Streams events
    from ``subscribe_session_events``, formatted via ``format_sse``.

    Returns:
        ``StreamingResponse`` with ``text/event-stream`` media type.
    """

    async def gen():
        """Yield SSE lines for each session event on ``thread_id``."""
        async for event in subscribe_session_events(thread_id):
            yield format_sse(event)

    return StreamingResponse(gen(), media_type="text/event-stream")


@router.post("/voice/stt/transcribe")
async def voice_stt_transcribe(audio: Annotated[UploadFile, File()]):
    """POST /api/voice/stt/transcribe — local speech-to-text for dock voice input.

    Request body: multipart ``audio`` file. Delegates to ``local_stt.transcribe_upload``.

    Returns:
        Transcription JSON from the STT service.

    Raises:
        HTTPException: 400 for empty audio or validation errors; 503 when STT is unavailable.
    """
    data = await audio.read()
    if not data:
        raise HTTPException(400, "empty audio")
    filename = audio.filename or "audio.webm"
    try:
        return await local_stt.transcribe_upload(data, filename=filename)
    except ValueError as e:
        raise HTTPException(400, str(e)) from e
    except RuntimeError as e:
        raise HTTPException(503, str(e)) from e


@router.post("/conversation/turn/stream")
async def conversation_turn_stream(body: AgentTurnRequest):
    """POST /api/conversation/turn/stream — primary Me-Mex dock turn (SSE).

    Body: ``AgentTurnRequest`` with ``text``, ``thread_id``, and ``context_json``
    (must include ``active_project_id`` or ``project_id``). Sets ``dock_turn`` on context
    and streams JSON chunks from ``astream_conversation_turn``.

    Returns:
        ``StreamingResponse`` (``text/event-stream``) of ``data: {chunk}\\n\\n`` lines.

    Raises:
        HTTPException: 400 when no project id is present in ``context_json``.
    """
    project_id = body.context_json.get("active_project_id") or body.context_json.get("project_id")
    if not project_id:
        raise HTTPException(400, "active_project_id required in context_json")
    ctx = {**body.context_json, "dock_turn": True}

    async def gen():
        """Yield SSE data frames for each conversation turn chunk."""
        async for chunk in astream_conversation_turn(
            project_id=project_id,
            thread_id=body.thread_id,
            text=body.text,
            context_json=ctx,
        ):
            import json

            yield f"data: {json.dumps(chunk)}\n\n"

    return StreamingResponse(gen(), media_type="text/event-stream")


@router.get("/agent/approvals")
def list_approvals(
    project_id: str,
    thread_id: str | None = None,
):
    """GET /api/agent/approvals — pending reorg layout approvals for the dock.

    Args:
        project_id: Project scope for ``ToolContext``.
        thread_id: Optional thread; defaults to ``"ui"`` when omitted.

    Returns:
        ``{"items": [...]}`` filtered to ``approval_type == "reorg"`` via ``dock_tools``.
    """
    store = get_store()
    ctx = ToolContext(project_id=project_id, thread_id=thread_id or "ui", store=store)
    data = dock_tools.list_pending_approvals(ctx)
    items = [i for i in data.get("items", []) if i.get("approval_type") == "reorg"]
    return {"items": items}


@router.get("/agent/jobs")
def list_agent_jobs(project_id: str, thread_id: str):
    """GET /api/agent/jobs — open supervisor jobs for a thread (excluding resolved).

    Args:
        project_id: Filter jobs to this project.
        thread_id: Session thread id.

    Returns:
        ``{"items": [...]}`` from ``job_runtime.list_open_jobs``, minus approve/dismiss.
    """
    return {
        "items": [
            job
            for job in job_runtime.list_open_jobs(thread_id)
            if job.get("project_id") == project_id
            and job.get("approval_resolution") not in {"approve", "dismiss"}
        ]
    }


class PendingJobPatchRequest(BaseModel):
    """Partial update body for editing a queued agent job before dispatch."""

    label: str | None = None
    request_text: str | None = None
    dispatch_context: dict[str, Any] | None = None
    edit_revision: int | None = None


@router.patch("/agent/jobs/{job_id}")
def patch_agent_job(
    job_id: str,
    body: PendingJobPatchRequest,
    project_id: str,
    thread_id: str,
):
    """PATCH /api/agent/jobs/{job_id} — edit pending job fields on the session plane.

    Query: ``project_id``, ``thread_id``. Body: optional ``label``, ``request_text``,
    ``dispatch_context``, ``edit_revision``. Calls ``job_runtime.update_pending_job``.

    Raises:
        HTTPException: 400 when the job cannot be updated (stale revision, not found).
    """
    try:
        return job_runtime.update_pending_job(
            thread_id,
            job_id,
            project_id=project_id,
            label=body.label,
            request_text=body.request_text,
            dispatch_context_patch=body.dispatch_context,
            edit_revision=body.edit_revision,
        )
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


@router.post("/agent/jobs/{job_id}/run")
def run_agent_job(job_id: str, project_id: str, thread_id: str):
    """POST /api/agent/jobs/{job_id}/run — dispatch a pending job into the LangGraph workflow.

    Query: ``project_id``, ``thread_id``. Callee: ``job_runtime.run_pending_job``.

    Raises:
        HTTPException: 400 when the job is not runnable.
    """
    try:
        return job_runtime.run_pending_job(thread_id, job_id, project_id=project_id)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


@router.post("/agent/jobs/{job_id}/{action}")
def control_agent_job(
    job_id: str,
    action: Literal["pause", "resume", "cancel", "delete"],
    project_id: str,
    thread_id: str,
):
    """POST /api/agent/jobs/{job_id}/{action} — lifecycle control for an in-flight job.

    Path ``action``: ``pause``, ``resume``, ``cancel``, or ``delete``. Query:
    ``project_id``, ``thread_id``. Callee: ``job_runtime.control_job``.

    Raises:
        HTTPException: 400 for invalid state transitions.
    """
    try:
        return job_runtime.control_job(
            thread_id,
            job_id,
            action,
            project_id=project_id,
        )
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


@router.get("/agent/nudges")
def list_nudges(project_id: str):
    """GET /api/agent/nudges — suggested next actions for the dock empty state.

    Args:
        project_id: Project scope for dock tool context.

    Returns:
        Payload from ``dock_tools.get_suggested_next_actions``.
    """
    store = get_store()
    ctx = ToolContext(project_id=project_id, thread_id="ui", store=store)
    return dock_tools.get_suggested_next_actions(ctx)


@router.post("/agent/resume")
def agent_resume(body: AgentResumeRequest):
    """POST /api/agent/resume — continue a interrupted graph or confirm a reorg approval.

    Body: ``AgentResumeRequest`` (``thread_id``, ``approval_id``, ``action``,
    ``context_json`` with project id). Resumes LangGraph via ``Command(resume=...)`` when
    ``snap.next`` is set; otherwise falls back to ``resume_approval`` for reorg pending rows.

    Returns:
        Status and graph-write fields from graph output or reorg handler.

    Raises:
        HTTPException: 400 on validation errors; 410 when approval is not a reorg confirm path.
    """
    store = get_store()
    project_id = body.context_json.get("active_project_id") or body.context_json.get("project_id")
    if not project_id:
        raise HTTPException(400, "active_project_id required")
    try:
        graph = get_compiled_graph()
        config = {"configurable": {"thread_id": body.thread_id}}
        snap = graph.get_state(config)
        if snap.next:
            from langgraph.types import Command

            result = graph.invoke(
                Command(
                    resume={
                        "action": body.action,
                        "approval_id": body.approval_id,
                    }
                ),
                config=config,
            )
            out = (result or {}).get("output") or {}
            payload = {
                "status": out.get("status", "resumed"),
                "graph_write": out.get("graph_write", False),
            }
            for key in (
                "concept_ids",
                "edges",
                "approval_id",
                "root_id",
                "reply",
                "approval_type",
                "scope_committed",
            ):
                if key in out:
                    payload[key] = out[key]
            return payload
        pending = store.list_pending(project_id, body.thread_id)
        match = next((i for i in pending if str(i.id) == str(body.approval_id)), None)
        if not match or match.approval_type != "reorg":
            raise HTTPException(
                410,
                "Only reorg layout changes are confirmed here; other writes auto-commit—revert the turn to undo.",
            )
        return resume_approval(
            store=store,
            project_id=project_id,
            thread_id=body.thread_id,
            approval_id=body.approval_id,
            action=body.action,
            context_json=body.context_json,
        )
    except Exception as e:
        raise HTTPException(400, str(e)) from e


@router.post("/conversation/turn/abort")
def conversation_turn_abort(body: TurnAbortRequest):
    """POST /api/conversation/turn/abort — signal abort for a streaming turn.

    Body: ``TurnAbortRequest`` with ``turn_id`` and ``thread_id``. Registers via
    ``register_abort`` so ``astream_conversation_turn`` can stop mid-stream.

    Returns:
        ``{"status": "aborted", "turn_id": ...}``.
    """
    register_abort(body.turn_id)
    return {"status": "aborted", "turn_id": body.turn_id}


@router.post("/agent/turn/revert")
def agent_turn_revert(body: TurnRevertRequest):
    """POST /api/agent/turn/revert — undo graph changes from a journaled turn.

    Body: ``TurnRevertRequest``. Callee: ``revert_turn`` with store and ``project_id``.

    Raises:
        HTTPException: 404 when the turn cannot be reverted.
    """
    store = get_store()
    try:
        return revert_turn(
            thread_id=body.thread_id,
            turn_id=body.turn_id,
            store=store,
            project_id=body.project_id,
        )
    except ValueError as exc:
        raise HTTPException(404, str(exc)) from exc


@router.get("/agent/jobs/history")
def agent_jobs_history(thread_id: str = Query(..., min_length=1)):
    """GET /api/agent/jobs/history — completed and past jobs for a thread (newest first).

    Args:
        thread_id: Session thread id.

    Returns:
        ``{"items": [...]}`` from ``list_job_history``, reversed for UI ordering.
    """
    items = list_job_history(thread_id)
    return {"items": list(reversed(items))}


@router.get("/agent/turns")
def agent_turns(thread_id: str = Query(..., min_length=1)):
    """GET /api/agent/turns — turn journal entries for revert and audit in the dock.

    Args:
        thread_id: Session thread id.

    Returns:
        ``{"items": [...]}`` from ``list_turn_journal``.
    """
    return {"items": list_turn_journal(thread_id)}


@router.delete("/graph/nodes/{node_id}")
def delete_node(project_id: str, node_id: str):
    """DELETE /api/graph/nodes/{node_id} — remove a node via reorg tools (UI graph edit).

    Query: ``project_id``. Callee: ``reorg_tools.delete_node``.

    Returns:
        Reorg tool result dict (graph mutation status).
    """
    store = get_store()
    ctx = ToolContext(project_id=project_id, thread_id="ui", store=store)
    return reorg_tools.delete_node(ctx, node_id=node_id)


@router.get("/graph/highlights/{thread_id}")
def get_highlights(thread_id: str):
    """GET /api/graph/highlights/{thread_id} — node ids highlighted after retrieval for a thread.

    Args:
        thread_id: Session thread whose highlight set is stored in Mongo.

    Returns:
        ``{"node_ids": [...]}`` from ``get_store().get_highlight_ids``.
    """
    return {"node_ids": get_store().get_highlight_ids(thread_id)}
