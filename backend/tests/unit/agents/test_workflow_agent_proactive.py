from app.agents.hitl.workflow_agent import run_workflow_agent


def test_scope_done_no_proactive_without_approval():
    out = run_workflow_agent(
        job={"status": "done", "worker": "project_scope", "label": "garbled stt"},
        worker_output={"reply": "ok", "graph_write": False},
    )
    assert out["proactive_script"] == ""
    assert out.get("proactive_meta") is None


def test_reorg_awaiting_approval_nudge():
    out = run_workflow_agent(
        job={"status": "awaiting_approval", "worker": "reorg", "label": "split hub"},
        worker_output={
            "reply": "preview",
            "approval_id": "a1",
            "approval_type": "reorg",
        },
    )
    assert out["proactive_script"] == ""
    assert out["proactive_meta"]["kind"] == "review"
    assert out["proactive_meta"]["worker"] == "reorg"
