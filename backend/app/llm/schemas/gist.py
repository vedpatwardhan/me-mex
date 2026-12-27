"""Structured outputs for gist finalize / revise chains."""

from __future__ import annotations

from pydantic import BaseModel, Field


class GistRootPayload(BaseModel):
    """ROOT paper title and gist body for graph commit."""

    title: str = Field(description="Short graph title for the ROOT paper node.")
    gist: str = Field(
        description="2–4 sentence gist stored as the ROOT description (immutable summary)."
    )
