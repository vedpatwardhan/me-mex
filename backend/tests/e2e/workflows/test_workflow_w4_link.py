import pytest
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


def test_w4_auto_commit_creates_edges(client, store, project_scoped):
    pid = project_scoped.id
    ctx = ToolContext(project_id=pid, thread_id="x", store=store)
    root = gist.create_or_update_root_gist(ctx, title="R", gist="g")
    hub = Node(
        _id=new_id("hub"),
        title="Hub",
        description="",
        node_kind=NodeKind.CONCEPT_M,
        project_id=pid,
    )
    store.upsert_node(hub)
    end, _ = post_conversation_turn_stream(
        client,
        text="Connect the selected ROOT to the Hub.",
        thread_id=f"w4b-{pid}",
        project_id=pid,
        context_json={"selected_node_ids": [root["root_id"]]},
    )
    assert turn_had_graph_write(end) or end.get("dispatched"), end
    if end.get("job_id"):
        job = wait_job_terminal(str(end["job_id"]))
        assert job and job.get("status") == "done", job
    neighbors = store.neighbors(root["root_id"])
    assert hub.id in neighbors or len(neighbors) > 0
