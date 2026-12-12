from app.db import ToolContext
from app.models import NodeKind
from app.tools import gist
from tests.colab_markers import LLM

pytestmark = LLM


def test_w7_root_then_staging_commit(client, store, project_scoped):
    pid = project_scoped.id
    ctx = ToolContext(project_id=pid, thread_id="w7", store=store)
    root_id = gist.create_or_update_root_gist(ctx, title="ERA", gist="Embodied rollout")["root_id"]
    staging = client.post(
        "/api/agent/turn",
        json={
            "text": "deep read staging",
            "thread_id": "w7",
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
    assert staging.json()["graph_write"] is True
    roots = [n for n in store.list_nodes(pid) if n.node_kind == NodeKind.ROOT]
    concepts = [n for n in store.list_nodes(pid) if n.node_kind == NodeKind.CONCEPT_I]
    assert len(roots) >= 1
    assert len(concepts) >= 1
