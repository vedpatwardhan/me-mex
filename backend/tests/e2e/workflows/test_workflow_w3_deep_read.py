import pytest
from app.db import ToolContext
from app.models import NodeKind
from app.tools import gist
from tests.colab_markers import LLM
from tests.dock_turn_http import (
    post_conversation_turn_stream,
    turn_had_graph_write,
    wait_job_terminal,
)

pytestmark = [pytest.mark.dock_turn_plane, *LLM, pytest.mark.slow]


def test_w3_staging_then_commit(client, store, project_scoped):
    pid = project_scoped.id
    ctx = ToolContext(project_id=pid, thread_id="w3", store=store)
    root_id = gist.create_or_update_root_gist(ctx, title="Paper", gist="Claim")["root_id"]
    end, _ = post_conversation_turn_stream(
        client,
        text="deep read this paper using the pasted excerpt",
        thread_id="w3",
        project_id=pid,
        custom_fields={
            "raw_text": (
                "A source excerpt describing the paper's method and results. "
                "The method uses sim-to-real transfer. Contact-rich manipulation "
                "requires careful policy design."
            ),
        },
        context_json={
            "selected_node_ids": [root_id],
            "resolved_refs": {"node_ids": [root_id]},
        },
    )
    assert turn_had_graph_write(end, timeout_s=180.0), end
    if end.get("job_id"):
        job = wait_job_terminal(str(end["job_id"]), timeout_s=180.0)
        assert job and job.get("status") == "done", job
    concepts = [n for n in store.list_nodes(pid) if n.node_kind == NodeKind.CONCEPT_I]
    assert len(concepts) >= 1
