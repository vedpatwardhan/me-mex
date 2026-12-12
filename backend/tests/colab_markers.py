"""Pytest markers for tests that hit Colab when backend/.env.test enables live LLM / reranker."""

import pytest

# Chat orchestration (supervisor, conversation, gist/intradoc chains).
LLM = [
    pytest.mark.llm,
    pytest.mark.xdist_group(name="llm"),
]

# Chat paths plus live decision reranker (retrieval worker).
LLM_AND_SCORER = [
    pytest.mark.llm,
    pytest.mark.scorer,
    pytest.mark.xdist_group(name="llm"),
]
