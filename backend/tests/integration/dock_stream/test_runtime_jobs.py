import pytest
from tests.colab_markers import LLM
from tests.dock_turn_http import post_conversation_turn_stream

pytestmark = [pytest.mark.dock_turn_plane, *LLM]


def test_turn_records_job_in_response(client, store, project_scoped):
    pid = project_scoped.id
    end, _ = post_conversation_turn_stream(
        client,
        text="hello",
        thread_id="lg-1",
        project_id=pid,
    )
    assert end.get("reply")
    jobs = end.get("jobs")
    assert isinstance(jobs, list)
    assert len(jobs) >= 1 or end.get("dispatched") is False
