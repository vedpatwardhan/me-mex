import pytest
from app.db import ToolContext
from app.models import NodeKind
from app.tools import gist
from tests.colab_markers import LLM

pytestmark = [*LLM, pytest.mark.slow]


def test_w3_staging_then_commit(client, store, project_scoped):
    pid = project_scoped.id
    ctx = ToolContext(project_id=pid, thread_id="w3", store=store)
    root_id = gist.create_or_update_root_gist(ctx, title="Paper", gist="Claim")["root_id"]
    r = client.post(
        "/api/agent/turn",
        json={
            "text": "deep read this paper",
            "thread_id": "w3",
            "context_json": {
                "active_project_id": pid,
                "custom_fields": {
                    "root_id": root_id,
                    "raw_text": (
                        "A source excerpt describing the paper's method and results. "
                        "The method uses sim-to-real transfer. Contact-rich manipulation "
                        "requires careful policy design."
                    ),
                },
            },
        },
    )
    assert r.json()["graph_write"] is True
    concepts = [n for n in store.list_nodes(pid) if n.node_kind == NodeKind.CONCEPT_I]
    assert len(concepts) >= 1
