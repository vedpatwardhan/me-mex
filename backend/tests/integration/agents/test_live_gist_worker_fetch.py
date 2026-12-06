"""Gist/intradoc workers with mocked fetch only (live gist_draft / intradoc chains)."""

import pytest
from app.agents import workers
from app.config import settings
from app.db import ToolContext

pytestmark = [pytest.mark.live_llm, pytest.mark.xdist_group(name="live_llm")]


def _skip_unless_live():
    if settings.CHAT_LLM_MODE != "live":
        pytest.skip("CHAT_LLM_MODE is not live (set in backend/.env.test)")
    if not settings.colab_inference_configured:
        pytest.skip("COLAB_INFERENCE_BASE_URL is not set in backend/.env.test")


@pytest.mark.live_llm
def test_live_gist_worker_fetches_resolved_source_and_summarizes(store, project, monkeypatch):
    _skip_unless_live()
    fetched_urls = []

    def fetch(_ctx, url):
        fetched_urls.append(url)
        return {
            "text": "# Paper from May 2026\n\nThe paper's actual methods and results.",
            "content_hash": "source-content-hash",
            "url": url,
            "status": "SUCCESS",
        }

    monkeypatch.setattr(workers.fetch_tool, "fetch_normalized_text", fetch)
    ctx = ToolContext(project_id=project.id, thread_id="gist-source", store=store)
    out = workers.gist_worker(
        ctx,
        "Give me a short summary of this paper.",
        {"custom_fields": {"paper": "https://arxiv.org/abs/2605.11550"}},
    )

    assert fetched_urls == ["https://arxiv.org/pdf/2605.11550"]
    assert out.get("source_summary")
    assert out["source_url"] == fetched_urls[0]
    assert out["graph_write"] is True
    root_id = out["result"]["root_id"]
    root = store.get_node(root_id)
    assert root.source_uri == fetched_urls[0]


@pytest.mark.live_llm
def test_live_gist_worker_does_not_summarize_when_fetch_is_empty(store, project, monkeypatch):
    _skip_unless_live()

    def fetch(_ctx, url):
        return {"text": "", "content_hash": "", "url": url, "status": "ERROR"}

    monkeypatch.setattr(workers.fetch_tool, "fetch_normalized_text", fetch)
    ctx = ToolContext(project_id=project.id, thread_id="gist-empty", store=store)

    out = workers.gist_worker(
        ctx,
        "Give me a short summary of this paper.",
        {"custom_fields": {"paper": "https://arxiv.org/pdf/2605.11550"}},
    )

    assert out["error"] is True
    assert out.get("source_summary") is None


@pytest.mark.live_llm
@pytest.mark.slow
def test_live_intradoc_uses_field_independent_source_resolution(store, project, monkeypatch):
    _skip_unless_live()
    fetched_urls = []

    def fetch(_ctx, url):
        fetched_urls.append(url)
        return {
            "text": "# Detailed Paper\n\nFull extracted text for concept analysis.",
            "content_hash": "intradoc-content-hash",
            "url": url,
            "status": "SUCCESS",
        }

    monkeypatch.setattr(workers.fetch_tool, "fetch_normalized_text", fetch)
    ctx = ToolContext(project_id=project.id, thread_id="intradoc-source", store=store)

    out = workers.intradoc_worker(
        ctx,
        "Please provide a detailed analysis of the linked paper.",
        {"custom_fields": {"reading_material": "https://arxiv.org/abs/2605.11550"}},
    )

    assert fetched_urls == ["https://arxiv.org/pdf/2605.11550"]
    assert out.get("graph_write") is True
    staging_key = out.get("staging_key")
    assert staging_key
    staging_bundle = store.get_staging(staging_key)
    assert staging_bundle.pending_url == fetched_urls[0]
