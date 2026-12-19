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


def test_link_turn_commits_edges_without_separate_resume(client, store, project_scoped):
    pid = project_scoped.id
    ctx = ToolContext(project_id=pid, thread_id="x", store=store)
    root = gist.create_or_update_root_gist(ctx, title="R", gist="g")
    hub = Node(
        _id=new_id("hub"),
        title="Insight hub",
        description="",
        node_kind=NodeKind.CONCEPT_M,
        project_id=pid,
    )
    store.upsert_node(hub)
    before = store._db.edges.count_documents({})
    end, _ = post_conversation_turn_stream(
        client,
        text="where does this paper connect?",
        thread_id="w4",
        project_id=pid,
        custom_fields={"root_id": root["root_id"]},
    )
    assert turn_had_graph_write(end), end
    assert not (end.get("details") or {}).get("approval_id")
    if end.get("job_id"):
        wait_job_terminal(str(end["job_id"]))
    after = store._db.edges.count_documents({})
    assert after > before
