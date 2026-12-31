import pytest
from app.agents.jobs import job_runtime
from app.db import ToolContext
from app.models import Node, NodeKind, new_id
from app.tools import gist
from tests.colab_markers import LLM
from tests.dock_turn_http import (
    post_conversation_turn_stream,
    turn_had_graph_write,
    wait_job_terminal,
)

pytestmark = [pytest.mark.dock_turn_plane, *LLM]


def test_link_turn_commits_edges_without_separate_resume(client, store, project_scoped):
    pid = project_scoped.id
    ctx = ToolContext(project_id=pid, thread_id="x", store=store)
    gist.create_or_update_root_gist(ctx, title="R", gist="g")
    hub = Node(
        _id=new_id("hub"),
        title="Insight hub",
        description="",
        node_kind=NodeKind.CONCEPT_M,
        project_id=pid,
    )
    store.upsert_node(hub)
    before = store._db.edges.count_documents({})
    thread_id = f"w4-explicit-{pid}"
    end, _ = post_conversation_turn_stream(
        client,
        text="Connect R to Insight hub.",
        thread_id=thread_id,
        project_id=pid,
    )
    assert turn_had_graph_write(end, timeout_s=120.0) or any(
        j.get("worker") == "link" for j in job_runtime.list_jobs(thread_id)
    ), end
    assert not (end.get("details") or {}).get("approval_id")
    job_id = end.get("job_id")
    if not job_id:
        link_jobs = [j for j in job_runtime.list_jobs(thread_id) if j.get("worker") == "link"]
        assert link_jobs, end
        job_id = link_jobs[-1].get("job_id")
    if job_id:
        wait_job_terminal(str(job_id), timeout_s=120.0)
    after = store._db.edges.count_documents({})
    assert after > before
