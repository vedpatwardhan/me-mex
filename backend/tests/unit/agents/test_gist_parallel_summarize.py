from dataclasses import replace

from app.agents import workers
from app.llm import get_chains
from app.llm.chains import set_chains_override
from langchain_core.runnables import RunnableLambda


def test_summarize_source_batches_chunk_calls(monkeypatch):
    monkeypatch.setattr(workers, "passage_chunk_size_chars", lambda: 2000)
    monkeypatch.setattr(workers.settings, "GIST_SUMMARY_CONCURRENCY", 3)
    invoke_count = {"n": 0}

    def gist_draft(inputs):
        invoke_count["n"] += 1
        return f"summary-{invoke_count['n']}"

    base = get_chains()
    set_chains_override(replace(base, gist_draft=RunnableLambda(gist_draft)))
    long_text = ("paragraph " * 400 + "\n\n") * 12
    try:
        out = workers._summarize_source(
            long_text,
            source_title="T",
            source_url="https://example.com",
            project_scope="scope",
        )
        assert out
        assert invoke_count["n"] >= 2
    finally:
        set_chains_override(None)
