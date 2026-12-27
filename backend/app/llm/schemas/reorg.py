"""Structured payloads for hub partition LLM."""

from __future__ import annotations

from pydantic import BaseModel, Field, model_validator


class SubConceptItem(BaseModel):
    sub_id_alias: str
    title: str
    description: str = Field(
        ...,
        description="Umbrella theme for neighbors assigned to this sub.",
    )


class RewireEdgeItem(BaseModel):
    neighbor_index: int
    connect_to_sub_alias: str | None = Field(default=None)
    connect_to_existing_neighbor_index: int | None = Field(default=None)
    description: str = ""

    @model_validator(mode="after")
    def exactly_one_rewire_target(self) -> RewireEdgeItem:
        alias = (self.connect_to_sub_alias or "").strip()
        has_sub = bool(alias)
        has_existing = self.connect_to_existing_neighbor_index is not None
        if has_sub == has_existing:
            raise ValueError(
                "Each rewired_edges row must set exactly one of "
                "connect_to_sub_alias or connect_to_existing_neighbor_index."
            )
        if has_existing and self.neighbor_index == self.connect_to_existing_neighbor_index:
            raise ValueError("connect_to_existing_neighbor_index must differ from neighbor_index.")
        return self


class OverflowNeighborItem(BaseModel):
    neighbor_index: int
    rationale: str = ""


class ReorgPartitionPayload(BaseModel):
    parent_title: str
    parent_description: str
    sub_concepts: list[SubConceptItem] = Field(default_factory=list)
    overflow_neighbors: list[OverflowNeighborItem] = Field(default_factory=list)
    rewired_edges: list[RewireEdgeItem] = Field(default_factory=list)
