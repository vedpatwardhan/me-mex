"""Structured outputs for intradoc revise chain."""

from __future__ import annotations

from pydantic import BaseModel, Field


class IntradocRevisePayload(BaseModel):
    """Revised title and body for a CONCEPT_I or intradoc ROOT anchor."""

    title: str = Field(description="Graph title after revision.")
    description: str = Field(description="Node description after revision.")
