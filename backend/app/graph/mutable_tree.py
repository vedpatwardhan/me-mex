"""Read model for metadata-backed mutable tree over uniform graph edges."""

from __future__ import annotations

from typing import TYPE_CHECKING

from app.graph.constants import MUTABLE_PARENT_META_KEY
from app.graph.mutable_parent import is_genesis_node, legacy_infer_mutable_parent_id
from app.models import Node, NodeKind

if TYPE_CHECKING:
    from app.db.store import Store


class MutableTreeIndex:
    """Mutable backbone rooted at genesis; parents from ``metadata.mutable_parent_id``."""

    def __init__(self, store: Store, project_id: str):
        self.store = store
        self.project_id = project_id
        self.nodes = store.list_nodes(project_id)
        self.edges = store.list_edges(project_id)
        self.node_map: dict[str, Node] = {n.id: n for n in self.nodes}
        self.genesis_id: str | None = None
        from app.errors import NotFoundError

        try:
            proj = store.get_project(project_id)
            if proj.genesis_node_id in self.node_map:
                self.genesis_id = proj.genesis_node_id
        except NotFoundError:
            pass
        if not self.genesis_id:
            for n in self.nodes:
                if is_genesis_node(n):
                    self.genesis_id = n.id
                    break

        self._parent: dict[str, str] = {}
        self._mutable_children: dict[str, list[str]] = {}
        self._direct_neighbors: dict[str, list[str]] = {}
        self.subtree_mut_height: dict[str, int] = {}
        self._build_mutable_tree()
        self._compute_mut_heights()

    def _is_mutable_vertex(self, node: Node) -> bool:
        if node.node_kind == NodeKind.ROOT:
            return False
        if node.node_kind == NodeKind.CONCEPT_I:
            return False
        return not bool(node.metadata.get("immutable"))

    def _build_mutable_tree(self) -> None:
        for e in self.edges:
            self._direct_neighbors.setdefault(e.source_id, []).append(e.target_id)
            self._direct_neighbors.setdefault(e.target_id, []).append(e.source_id)

        for n in self.nodes:
            if not self._is_mutable_vertex(n):
                continue
            parent_id = n.metadata.get(MUTABLE_PARENT_META_KEY)
            if not parent_id:
                parent_id = legacy_infer_mutable_parent_id(n.id, self.edges, self.node_map)
            if not parent_id:
                continue
            parent = self.node_map.get(parent_id)
            if not parent or not self._is_mutable_vertex(parent):
                continue
            child_id = n.id
            if child_id in self._parent and self._parent[child_id] != parent_id:
                continue
            self._parent[child_id] = parent_id
            self._mutable_children.setdefault(parent_id, []).append(child_id)

        for pid, kids in self._mutable_children.items():
            self._mutable_children[pid] = sorted(set(kids))

    def _compute_mut_heights(self) -> None:
        if not self.genesis_id:
            return

        def mut_height(nid: str, visiting: set[str]) -> int:
            if nid in visiting:
                return 0
            visiting.add(nid)
            kids = [
                c
                for c in self._mutable_children.get(nid, [])
                if c in self.node_map and self._is_mutable_vertex(self.node_map[c])
            ]
            if not kids:
                self.subtree_mut_height[nid] = 0
                return 0
            h = 1 + max(mut_height(c, visiting) for c in kids)
            self.subtree_mut_height[nid] = h
            return h

        mut_height(self.genesis_id, set())

    def parent_of(self, node_id: str) -> str | None:
        return self._parent.get(node_id)

    def degree(self, node_id: str) -> int:
        return len(self._direct_neighbors.get(node_id, []))
