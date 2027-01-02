"""Guards for POST /api/agent/resume (reorg + placement, no legacy LangGraph turn graph)."""

from __future__ import annotations

import inspect

from app.api import routes


def test_agent_resume_handler_uses_resume_approval():
    source = inspect.getsource(routes.agent_resume)
    assert "resume_approval" in source
    assert "placement" in source
    assert "get_compiled_graph" not in source
    assert "Command(" not in source
