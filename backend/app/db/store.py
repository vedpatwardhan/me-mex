"""Mongo persistence for deterministic tools."""

from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Any

from pymongo import MongoClient

from app.config import settings
from app.errors import ImmutableNodeViolation, NotFoundError
from app.graph.constants import MUTABLE_PARENT_META_KEY
from app.models import (
    Edge,
    Node,
    NodeKind,
    PendingApproval,
    Project,
    new_id,
)

GENESIS_TITLE = "Genesis"
GLOBAL_PROJECT_ID = "global"
GLOBAL_PROJECT_NAME = "Global Graph"
MUTABLE_KINDS = {NodeKind.CONCEPT_M, NodeKind.INSIGHT, NodeKind.NOTE, NodeKind.TODO}


@dataclass
class ToolContext:
    """Project/thread scope and ``Store`` handle for deterministic tools."""

    project_id: str
    thread_id: str = "default"
    store: Store = None  # type: ignore[assignment]


class Store:
    """Mongo persistence for projects, graph, passages, and dock."""

    def __init__(self, db_name: str | None = None):
        """Open a Mongo client; default database from settings."""
        self._client = MongoClient(settings.MONGO_URI, serverSelectionTimeoutMS=2000)
        self._db = self._client[db_name or settings.DB_NAME]

    def close(self) -> None:
        """Close the underlying Mongo client."""
        self._client.close()

    # --- projects ---

    def create_project(self, name: str, project_id: str | None = None) -> Project:
        """Insert project row and genesis CONCEPT_M hub node."""
        pid = project_id or new_id("proj")
        genesis_id = f"genesis_{pid}"
        project = Project(
            _id=pid,
            name=name,
            introduction="",
            genesis_node_id=genesis_id,
        )
        genesis = Node(
            _id=genesis_id,
            title=GENESIS_TITLE,
            description="Project spine",
            node_kind=NodeKind.CONCEPT_M,
            project_id=pid,
            metadata={"genesis": True},
        )
        self._db.projects.insert_one(project.to_mongo())
        self.upsert_node(genesis)
        self._db.projects.update_one(
            {"_id": pid},
            {"$push": {"node_ids": genesis_id}},
        )
        return project

    def ensure_global_project(self) -> Project:
        """Idempotent default workspace (empty scope, genesis node only)."""
        try:
            return self.get_project(GLOBAL_PROJECT_ID)
        except NotFoundError:
            return self.create_project(
                name=GLOBAL_PROJECT_NAME,
                project_id=GLOBAL_PROJECT_ID,
            )

    def get_project(self, project_id: str) -> Project:
        """Load project by id or raise ``NotFoundError``."""
        doc = self._db.projects.find_one({"_id": project_id})
        if not doc:
            raise NotFoundError(project_id)
        return Project(
            _id=doc["_id"],
            name=doc["name"],
            introduction=doc.get("introduction") or doc.get("description", ""),
            genesis_node_id=doc.get("genesis_node_id", f"genesis_{project_id}"),
            created_at=doc.get("created_at", time.time()),
        )

    def list_projects(self) -> list[dict[str, Any]]:
        """Return raw project documents sorted by creation time."""
        return list(self._db.projects.find().sort("created_at", 1))

    def update_project_scope(self, project_id: str, introduction: str) -> None:
        """Set project introduction and mirror text on genesis node."""
        self._db.projects.update_one(
            {"_id": project_id},
            {"$set": {"introduction": introduction, "description": introduction}},
        )
        proj = self.get_project(project_id)
        self._db.nodes.update_one(
            {"_id": proj.genesis_node_id},
            {"$set": {"description": introduction, "updated_at": time.time()}},
        )

    # --- nodes ---

    def get_node(self, node_id: str) -> Node:
        """Fetch one node as ``Node`` or raise ``NotFoundError``."""
        node = self.find_node(node_id)
        if node is None:
            raise NotFoundError(node_id)
        return node

    def find_node(self, node_id: str) -> Node | None:
        """Return a node when present, else ``None`` (no exception)."""
        doc = self._db.nodes.find_one({"_id": node_id})
        if not doc:
            return None
        return Node.from_mongo(doc)

    def upsert_node(self, node: Node) -> None:
        """Replace or insert a node document with ``project_ids`` index field."""
        doc = node.to_mongo()
        doc["project_ids"] = [node.project_id]
        self._db.nodes.replace_one({"_id": node.id}, doc, upsert=True)

    def delete_node(self, node_id: str, *, force: bool = False) -> None:
        """Remove node and incident edges; immutable nodes require ``force``."""
        node = self.get_node(node_id)
        if not force and self._is_immutable(node):
            raise ImmutableNodeViolation(f"Cannot delete {node_id}")
        self._db.nodes.delete_one({"_id": node_id})
        self._db.edges.delete_many({"$or": [{"source_id": node_id}, {"target_id": node_id}]})

    def list_nodes(self, project_id: str, kinds: list[NodeKind] | None = None) -> list[Node]:
        """List nodes in project, optionally filtered by ``NodeKind``."""
        query: dict[str, Any] = {"project_ids": project_id}
        docs = self._db.nodes.find(query)
        nodes = [Node.from_mongo(d) for d in docs]
        if kinds:
            nodes = [n for n in nodes if n.node_kind in kinds]
        return nodes

    def _is_immutable(self, node: Node) -> bool:
        """True for ROOT, CONCEPT_I, or nodes with ``metadata.immutable``."""
        if node.node_kind == NodeKind.ROOT:
            return True
        if node.node_kind == NodeKind.CONCEPT_I:
            return True
        return bool(node.metadata.get("immutable"))

    def assert_mutable(self, node_id: str) -> Node:
        """Return node or raise ``ImmutableNodeViolation``."""
        node = self.get_node(node_id)
        if self._is_immutable(node):
            raise ImmutableNodeViolation(node_id)
        return node

    # --- edges ---

    def add_edge(self, edge: Edge) -> None:
        """Upsert an edge document by id."""
        self._db.edges.replace_one({"_id": edge.id}, edge.to_mongo(), upsert=True)

    def remove_edge(self, edge_id: str) -> None:
        """Delete edge by primary key."""
        self._db.edges.delete_one({"_id": edge_id})

    def list_edges(self, project_id: str) -> list[Edge]:
        """All edges tagged with ``project_ids`` containing ``project_id``."""
        out: list[Edge] = []
        for doc in self._db.edges.find({"project_ids": project_id}):
            out.append(
                Edge(
                    _id=doc["_id"],
                    source_id=doc["source_id"],
                    target_id=doc["target_id"],
                    note=doc.get("note") or doc.get("description", ""),
                    project_id=project_id,
                    created_at=doc.get("created_at", time.time()),
                )
            )
        return out

    def find_edge(self, source_id: str, target_id: str) -> Edge | None:
        """Find an undirected edge between two node ids, if any."""
        doc = self._db.edges.find_one(
            {
                "$or": [
                    {"source_id": source_id, "target_id": target_id},
                    {"source_id": target_id, "target_id": source_id},
                ]
            }
        )
        if not doc:
            return None
        return Edge(
            _id=doc["_id"],
            source_id=doc["source_id"],
            target_id=doc["target_id"],
            note=doc.get("note") or doc.get("description", ""),
            project_id=(doc.get("project_ids") or ["global"])[0],
        )

    def neighbors(self, node_id: str) -> list[str]:
        """Adjacent node ids across all incident edges."""
        ids: set[str] = set()
        for doc in self._db.edges.find({"$or": [{"source_id": node_id}, {"target_id": node_id}]}):
            other = doc["target_id"] if doc["source_id"] == node_id else doc["source_id"]
            ids.add(other)
        return list(ids)

    def degree(self, node_id: str) -> int:
        """Count of neighbor nodes for ``node_id``."""
        return len(self.neighbors(node_id))

    def delete_edges_between(self, a_id: str, b_id: str, project_id: str) -> None:
        """Remove all edges between two node ids in a project."""
        for edge in self.list_edges(project_id):
            if (edge.source_id == a_id and edge.target_id == b_id) or (
                edge.source_id == b_id and edge.target_id == a_id
            ):
                self.remove_edge(edge.id)

    def set_mutable_parent(self, child_id: str, parent_id: str, project_id: str) -> None:
        """Persist tree parent on child metadata and ensure a single child→parent edge."""
        child = self.get_node(child_id)
        old_parent = child.metadata.get(MUTABLE_PARENT_META_KEY)
        meta = dict(child.metadata)
        meta[MUTABLE_PARENT_META_KEY] = parent_id
        child.metadata = meta
        child.updated_at = time.time()
        self.upsert_node(child)

        if old_parent and old_parent != parent_id:
            self.delete_edges_between(child_id, old_parent, project_id)
        self.delete_edges_between(child_id, parent_id, project_id)
        if not self.find_edge(child_id, parent_id):
            self.add_edge(
                Edge(
                    _id=new_id("edge"),
                    source_id=child_id,
                    target_id=parent_id,
                    project_id=project_id,
                )
            )

    # --- passages ---

    def upsert_passage(self, passage_id: str, doc_id: str, text: str, index: int = 0) -> None:
        """Store passage text linked to a document/root id."""
        self._db.passages.replace_one(
            {"_id": passage_id},
            {
                "_id": passage_id,
                "doc_id": doc_id,
                "chunk_index": index,
                "text_content": text,
                "created_at": time.time(),
            },
            upsert=True,
        )

    def get_passages(self, passage_ids: list[str]) -> list[dict[str, Any]]:
        """Batch-fetch passage documents by id."""
        return list(self._db.passages.find({"_id": {"$in": passage_ids}}))

    # --- dock ---

    def enqueue_approval(self, item: PendingApproval) -> str:
        """Insert dock pending-approval row; return approval id."""
        self._db.pending_approvals.insert_one(item.model_dump(by_alias=True))
        return item.id

    def list_pending(self, project_id: str, thread_id: str | None = None) -> list[PendingApproval]:
        """Pending approvals for project, optionally scoped to thread."""
        q: dict[str, Any] = {"project_id": project_id, "status": "pending"}
        if thread_id:
            q["thread_id"] = thread_id
        return [
            PendingApproval(**d) for d in self._db.pending_approvals.find(q).sort("created_at", 1)
        ]

    def update_pending_approval(
        self,
        approval_id: str,
        *,
        title: str | None = None,
        payload: dict[str, Any] | None = None,
    ) -> None:
        """Patch title and/or payload on a still-pending approval."""
        sets: dict[str, Any] = {}
        if title is not None:
            sets["title"] = title
        if payload is not None:
            sets["payload"] = payload
        if not sets:
            return
        self._db.pending_approvals.update_one(
            {"_id": approval_id, "status": "pending"},
            {"$set": sets},
        )

    def resolve_approval(self, approval_id: str, action: str) -> PendingApproval:
        """Mark approval approved or dismissed; return updated model."""
        doc = self._db.pending_approvals.find_one({"_id": approval_id})
        if not doc:
            raise NotFoundError(approval_id)
        status = "approved" if action == "approve" else "dismissed"
        self._db.pending_approvals.update_one({"_id": approval_id}, {"$set": {"status": status}})
        doc["status"] = status
        return PendingApproval(**doc)

    # --- highlights (session) ---

    def set_highlight_ids(self, thread_id: str, node_ids: list[str]) -> None:
        """Replace session highlight node id list for a thread."""
        self._db.highlights.replace_one(
            {"_id": thread_id},
            {"_id": thread_id, "node_ids": node_ids},
            upsert=True,
        )

    def get_highlight_ids(self, thread_id: str) -> list[str]:
        """Return highlighted node ids for thread (empty if none)."""
        doc = self._db.highlights.find_one({"_id": thread_id})
        return doc.get("node_ids", []) if doc else []


_store: Store | None = None


def get_store(db_name: str | None = None) -> Store:
    """Process singleton ``Store``; explicit ``db_name`` returns a fresh instance."""
    global _store
    if db_name is not None:
        return Store(db_name=db_name)
    if _store is None:
        _store = Store()
    return _store
