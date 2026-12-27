"""P1 scope: incremental correction vs full replace (live agents, auto-commit)."""

from uuid import uuid4

import pytest
from tests.colab_markers import LLM
from tests.dock_turn_http import post_conversation_turn_stream, scope_turn_committed

pytestmark = [pytest.mark.dock_turn_plane, *LLM]


def test_scope_incremental_correction_keeps_baseline(client, empty_project, store):
    baseline = (
        "Explore recursive self-improvement (RSI): autonomous model improvement via "
        "weights-based programming, distillation, and research papers."
    )
    thread_id = f"p1-incremental-{uuid4().hex}"
    store.update_project_scope(empty_project.id, baseline)

    end, _ = post_conversation_turn_stream(
        client,
        text=(
            "save scope: Explore recursive self-improvement (RSI): autonomous model "
            "improvement via weight-based programming, distillation, and research papers."
        ),
        thread_id=thread_id,
        project_id=empty_project.id,
    )
    scope_turn_committed(store, empty_project.id, thread_id, end, timeout_s=180.0)
    intro = store.get_project(empty_project.id).introduction or ""
    assert "weight-based" in intro or "weights-based" in intro
    assert "RSI" in intro or "recursive" in intro.lower()


def test_scope_full_replace(client, empty_project, store):
    baseline = "Robotics manipulation for warehouse picking."
    thread_id = f"p1-replace-{uuid4().hex}"
    store.update_project_scope(empty_project.id, baseline)

    end, _ = post_conversation_turn_stream(
        client,
        text=(
            "save scope: This project is computational biology and protein structure, "
            "not robotics or warehouse manipulation."
        ),
        thread_id=thread_id,
        project_id=empty_project.id,
    )
    scope_turn_committed(store, empty_project.id, thread_id, end, timeout_s=180.0)
    intro = (store.get_project(empty_project.id).introduction or "").lower()
    assert "biology" in intro or "protein" in intro or "computational" in intro
