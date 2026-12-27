import pytest
from app.config import settings
from app.ingest.pipeline import summarize_source_text

pytestmark = [pytest.mark.llm, pytest.mark.xdist_group(name="llm")]


def _skip_unless_live():
    if settings.CHAT_LLM_MODE != "live":
        pytest.skip("CHAT_LLM_MODE is not live (set in backend/.env.test)")
    if not settings.colab_inference_configured:
        pytest.skip("COLAB_INFERENCE_BASE_URL is not set in backend/.env.test")


@pytest.mark.llm
@pytest.mark.slow
def test_live_summarize_source_batches_chunk_calls(monkeypatch):
    _skip_unless_live()
    monkeypatch.setattr("app.ingest.pipeline.passage_chunk_size_chars", lambda: 2000)
    monkeypatch.setattr(settings, "GIST_SUMMARY_CONCURRENCY", 3)
    long_text = ("paragraph " * 400 + "\n\n") * 12
    out = summarize_source_text(
        long_text,
        source_title="T",
        source_url="https://example.com",
        project_scope="scope",
    )
    assert out
    assert len(str(out)) > 10


@pytest.mark.llm
@pytest.mark.slow
def test_long_source_gist_map_reduce_path_smoke(monkeypatch):
    """Structural path: many chunks should still return a non-empty summary (live gist_summarize)."""
    if settings.CHAT_LLM_MODE != "live":
        pytest.skip("live only")
    if not settings.colab_inference_configured:
        pytest.skip("colab not configured")
    monkeypatch.setattr("app.ingest.pipeline.passage_chunk_size_chars", lambda: 12000)
    long_document = "Research finding. " * 800
    result = summarize_source_text(
        long_document,
        source_title="Long paper",
        source_url="https://example.com/paper.pdf",
        project_scope="",
    )
    assert result
