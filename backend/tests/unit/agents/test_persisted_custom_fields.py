import pytest
from app.agents.session.session_plane import (
    merge_persisted_custom_fields,
    persisted_custom_fields_for_checkpoint,
)
from app.services.checkpoints import JsonCheckpointStore


@pytest.mark.dock_turn_plane
def test_merge_persisted_custom_fields_keeps_non_url_across_turns(monkeypatch):
    ckpt = JsonCheckpointStore()
    thread_id = "t-persist-fields"
    ckpt.save(
        thread_id,
        {
            "persisted_custom_fields": {
                "paper": "https://arxiv.org/pdf/1234",
                "topic": "manipulation",
            }
        },
    )
    monkeypatch.setattr(
        "app.agents.session.session_plane._checkpoint",
        ckpt,
    )
    merged = merge_persisted_custom_fields(
        thread_id,
        {"notes": "follow-up detail"},
    )
    assert merged["paper"] == "https://arxiv.org/pdf/1234"
    assert merged["topic"] == "manipulation"
    assert merged["notes"] == "follow-up detail"


@pytest.mark.dock_turn_plane
def test_merge_persisted_custom_fields_keeps_incoming_raw_text_one_turn(monkeypatch):
    ckpt = JsonCheckpointStore()
    monkeypatch.setattr("app.agents.session.session_plane._checkpoint", ckpt)
    merged = merge_persisted_custom_fields(
        "t-raw",
        {"raw_text": "Excerpt for deep read.", "paper": "https://arxiv.org/pdf/1"},
    )
    assert merged["raw_text"] == "Excerpt for deep read."
    assert merged["paper"] == "https://arxiv.org/pdf/1"


@pytest.mark.dock_turn_plane
def test_persisted_custom_fields_for_checkpoint_excludes_raw_text():
    out = persisted_custom_fields_for_checkpoint(
        {"raw_text": "secret", "name": "Ved", "paper": "https://x"}
    )
    assert "raw_text" not in out
    assert out["name"] == "Ved"
    assert out["paper"] == "https://x"
