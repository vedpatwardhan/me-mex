from app.agents.dock.conversation_utterance import format_dispatch_interim_reply


def test_dispatch_interim_template_no_reorg_wording():
    text = format_dispatch_interim_reply(
        {
            "job_count": 2,
            "workers": ["gist", "link"],
            "require_reorg_confirm": False,
        }
    )
    assert "reorg" not in text.lower()
    assert "gist" in text


def test_dispatch_interim_single_gist():
    text = format_dispatch_interim_reply(
        {"worker_kind": "gist", "already_running": False, "require_reorg_confirm": False}
    )
    assert "gist" in text
    assert "Confirm" not in text
