"""Job control worker — pause/resume/cancel dock jobs."""

from __future__ import annotations

from app.db import ToolContext


def job_control_worker(ctx: ToolContext, text: str, context: dict) -> dict:
    """Apply the Supervisor's selected action to an existing background job."""
    from app.agents.jobs import job_runtime
    from app.llm.schemas.workers import job_action_for_intent

    decision = context.get("supervisor_decision") or {}
    intent = str(decision.get("intent") or "")
    action = job_action_for_intent(intent)
    job_id = decision.get("target_id")
    if not action or not job_id:
        return {
            "reply": "I couldn't identify which job to control. Please specify the job shown in the queue.",
            "graph_write": False,
        }
    try:
        if action == "run":
            job = job_runtime.run_pending_job(
                ctx.thread_id,
                str(job_id),
                project_id=ctx.project_id,
            )
        else:
            job = job_runtime.control_job(
                ctx.thread_id,
                str(job_id),
                str(action),
                project_id=ctx.project_id,
            )
    except ValueError as exc:
        return {"reply": str(exc), "graph_write": False, "error": True}

    worker = str(job.get("worker") or job.get("kind") or "background")
    replies = {
        "pause": f"I’ve paused the {worker} job.",
        "resume": f"I’ve resumed the {worker} job.",
        "cancel": f"I’ve cancelled the {worker} job.",
        "delete": f"I’ve removed the {worker} job from the queue.",
        "run": f"I’ve started the pending {worker} job.",
    }
    return {
        "reply": replies[str(action)],
        "job_id": str(job_id),
        "job_action": str(action),
        "job_status": job.get("status"),
        "worker": worker,
        "graph_write": False,
    }
