"""Domain models aligned with me-mex/docs/03-graph-and-memory.md."""

from __future__ import annotations

import time
import uuid
from enum import Enum
from typing import Any, Literal

from pydantic import BaseModel, Field


class NodeKind(str, Enum):
    """Kinds of graph nodes stored in Mongo and shown in the workspace canvas."""

    ROOT = "ROOT"
    CONCEPT_I = "CONCEPT_I"
    CONCEPT_M = "CONCEPT_M"
    INSIGHT = "INSIGHT"
    NOTE = "NOTE"
    TODO = "TODO"


class TodoStatus(str, Enum):
    """Lifecycle state for TODO nodes in the knowledge graph."""

    open = "open"
    done = "done"


def new_id(prefix: str) -> str:
    """Generate a short prefixed identifier for new domain records.

    Args:
        prefix: Logical namespace (e.g. ``node``, ``edge``, ``project``).

    Returns:
        String ``{prefix}_{12-hex-chars}`` suitable for Mongo ``_id`` fields.
    """
    return f"{prefix}_{uuid.uuid4().hex[:12]}"


class Node(BaseModel):
    """A single vertex in a project's knowledge graph (ROOT, concepts, notes, todos)."""

    id: str = Field(alias="_id")
    title: str
    description: str = ""
    node_kind: NodeKind
    project_id: str
    source_uri: str | None = None
    passage_ids: list[str] = Field(default_factory=list)
    parent_root_id: str | None = None
    metadata: dict[str, Any] = Field(default_factory=dict)
    created_at: float = Field(default_factory=time.time)
    updated_at: float = Field(default_factory=time.time)

    def to_mongo(self) -> dict[str, Any]:
        """Serialize the node for Mongo insert/update with frontend-compatible fields.

        Returns:
            Dict keyed by ``_id``, including ``node_type`` and enriched ``metadata``.
        """
        doc = self.model_dump(by_alias=True)
        doc["metadata"] = {**doc.get("metadata", {}), "node_kind": self.node_kind.value}
        doc["node_type"] = "ROOT" if self.node_kind == NodeKind.ROOT else "concept"
        if self.node_kind == NodeKind.CONCEPT_I:
            doc["metadata"]["immutable"] = True
        return doc

    @classmethod
    def from_mongo(cls, doc: dict[str, Any]) -> Node:
        """Hydrate a ``Node`` from a Mongo document (legacy field aliases supported).

        Args:
            doc: Raw Mongo document with ``_id``, optional ``project_ids``, and ``metadata``.

        Returns:
            Validated ``Node`` instance.
        """
        kind = doc.get("metadata", {}).get("node_kind") or "CONCEPT_M"
        return cls(
            _id=doc["_id"],
            title=doc.get("title", ""),
            description=doc.get("description", ""),
            node_kind=NodeKind(kind),
            project_id=(doc.get("project_ids") or [doc.get("project_id", "")])[0]
            if doc.get("project_ids")
            else doc.get("project_id", "global"),
            source_uri=doc.get("metadata", {}).get("source_uri"),
            passage_ids=doc.get("passage_ids") or [],
            parent_root_id=doc.get("metadata", {}).get("parent_root_id"),
            metadata=doc.get("metadata") or {},
            created_at=doc.get("created_at", time.time()),
            updated_at=doc.get("updated_at", time.time()),
        )


class Edge(BaseModel):
    """Directed link between two nodes within one project."""

    id: str = Field(alias="_id")
    source_id: str
    target_id: str
    note: str = ""
    project_id: str
    created_at: float = Field(default_factory=time.time)

    def to_mongo(self) -> dict[str, Any]:
        """Serialize the edge for Mongo with ``project_ids`` and description aliases.

        Returns:
            Dict ready for the graph store's edges collection.
        """
        return {
            "_id": self.id,
            "source_id": self.source_id,
            "target_id": self.target_id,
            "description": self.note,
            "note": self.note,
            "project_ids": [self.project_id],
            "metadata": {},
            "created_at": self.created_at,
        }


class Project(BaseModel):
    """Top-level workspace container with a genesis ROOT node on creation."""

    id: str = Field(alias="_id")
    name: str
    introduction: str = ""
    genesis_node_id: str = ""
    created_at: float = Field(default_factory=time.time)

    def to_mongo(self) -> dict[str, Any]:
        """Serialize the project for Mongo including empty ``node_ids`` / ``edge_ids`` lists.

        Returns:
            Dict keyed by ``_id`` for the projects collection.
        """
        return {
            "_id": self.id,
            "name": self.name,
            "description": self.introduction,
            "introduction": self.introduction,
            "genesis_node_id": self.genesis_node_id,
            "created_at": self.created_at,
            "node_ids": [],
            "edge_ids": [],
        }


class StagingConcept(BaseModel):
    """Proposed concept from ingest extraction before commit into the live graph."""

    concept_id: str
    title: str
    description: str = ""
    passage_indices: list[int] = Field(default_factory=list)
    dropped: bool = False


class StagingPassage(BaseModel):
    """Chunk of source text indexed for mapping staged concepts during ingest."""

    passage_index: int
    text: str


class StagingBundle(BaseModel):
    """In-memory ingest staging payload (URL, passages, concepts) prior to graph write."""

    root_id: str | None = None
    pending_url: str | None = None
    source_title: str = ""
    doc_description: str = ""
    doc_type: str = "paper"
    content_hash: str = ""
    concepts: list[StagingConcept] = Field(default_factory=list)
    passages: list[StagingPassage] = Field(default_factory=list)
    updated_at: float = Field(default_factory=time.time)


class PendingApproval(BaseModel):
    """Human-in-the-loop approval record (reorg layout, scope commits) tied to a thread."""

    id: str = Field(alias="_id")
    project_id: str
    thread_id: str
    approval_type: str
    title: str
    payload: dict[str, Any] = Field(default_factory=dict)
    status: Literal["pending", "approved", "dismissed"] = "pending"
    created_at: float = Field(default_factory=time.time)


class AgentTurnRequest(BaseModel):
    """Turn envelope for dock streaming: user text, thread, and session context.

    Set ``context_json.dock_turn`` (or use POST ``/api/conversation/turn/stream``, which sets it)
    to route through plane-1 voice on the conversation turn path.
    """

    text: str
    thread_id: str
    context_json: dict[str, Any] = Field(default_factory=dict)


class AgentResumeRequest(BaseModel):
    """Resume a paused LangGraph turn or confirm a pending reorg approval from the dock."""

    thread_id: str
    approval_id: str
    action: Literal["approve", "dismiss"]
    context_json: dict[str, Any] = Field(default_factory=dict)


class TurnAbortRequest(BaseModel):
    """Cancel an in-flight streamed turn identified by turn journal ``turn_id``."""

    thread_id: str
    turn_id: str


class TurnRevertRequest(BaseModel):
    """Undo graph side-effects recorded for a completed turn in the turn journal."""

    thread_id: str
    turn_id: str
    project_id: str
