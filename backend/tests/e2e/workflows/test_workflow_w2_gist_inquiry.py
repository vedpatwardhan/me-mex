import pytest
from tests.colab_markers import LLM
from tests.dock_turn_http import post_conversation_turn_stream

pytestmark = [pytest.mark.dock_turn_plane, *LLM]


def test_gist_inquiry_no_root(client, store, project_scoped):
    post_conversation_turn_stream(
        client,
        text="What's the gist of this paper?",
        thread_id="w2",
        project_id=project_scoped.id,
    )
    roots = [n for n in store.list_nodes(project_scoped.id) if n.node_kind.value == "ROOT"]
    assert len(roots) == 0


def test_direct_gist_commit(client, store, project_scoped):
    end, _ = post_conversation_turn_stream(
        client,
        text="Commit a ROOT titled ERA; the gist is: Embodied rollout",
        thread_id="w2b",
        project_id=project_scoped.id,
        custom_fields={
            "title": "ERA",
            "gist": "Embodied rollout",
        },
    )
    from tests.dock_turn_http import turn_had_graph_write, wait_job_terminal

    assert turn_had_graph_write(end), end
    if end.get("job_id"):
        job = wait_job_terminal(str(end["job_id"]))
        assert job and job.get("status") == "done"
        details = job.get("output") or {}
        assert details.get("root_id") or details.get("gist_saved") or details.get("graph_write")
