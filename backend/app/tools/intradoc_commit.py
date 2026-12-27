"""Commit intradoc analysis bundles to CONCEPT_I nodes and passages."""

from __future__ import annotations

from app.db import ToolContext
from app.models import IntradocBundle, IntradocConcept, IntradocPassage, Node, NodeKind, new_id
from app.services.timing import timed_tool


def build_intradoc_bundle_from_analysis(
    *,
    root_id: str | None,
    pending_url: str | None,
    source_title: str,
    doc_description: str,
    doc_type: str,
    content_hash: str,
    concepts: list[dict],
    passages: list[dict],
) -> IntradocBundle:
    """Build an ``IntradocBundle`` from pipeline / chain LLM output."""
    return IntradocBundle(
        root_id=root_id,
        pending_url=pending_url,
        source_title=source_title,
        doc_description=doc_description,
        doc_type=doc_type,
        content_hash=content_hash,
        concepts=[IntradocConcept(**c) for c in concepts],
        passages=[IntradocPassage(**p) for p in (passages or [])],
    )


@timed_tool
def commit_intradoc_bundle(
    ctx: ToolContext,
    *,
    bundle: IntradocBundle,
    root_id: str,
) -> dict:
    """Materialize passages and immutable CONCEPT_I nodes under a ROOT."""
    root = ctx.store.get_node(root_id)
    if root.node_kind != NodeKind.ROOT:
        raise ValueError("commit requires ROOT parent")
    passage_ids_by_index: dict[int, str] = {}
    for passage in bundle.passages:
        passage_id = new_id("pass")
        ctx.store.upsert_passage(
            passage_id,
            root_id,
            passage.text,
            index=passage.passage_index,
        )
        passage_ids_by_index[passage.passage_index] = passage_id
    created: list[str] = []
    for concept_index, concept in enumerate(bundle.concepts):
        if concept.dropped:
            continue
        cid = new_id("ci")
        passage_ids = [
            passage_ids_by_index[index]
            for index in concept.passage_indices
            if index in passage_ids_by_index
        ]
        if not bundle.passages:
            passage_id = new_id("pass")
            ctx.store.upsert_passage(
                passage_id,
                root_id,
                concept.description or concept.title,
                index=concept_index,
            )
            passage_ids = [passage_id]
        elif not passage_ids:
            raise ValueError(f"concept {concept.concept_id} has no source passages")
        node = Node(
            _id=cid,
            title=concept.title,
            description=concept.description,
            node_kind=NodeKind.CONCEPT_I,
            project_id=ctx.project_id,
            passage_ids=passage_ids,
            parent_root_id=root_id,
            metadata={"immutable": True, "parent_root_id": root_id},
        )
        ctx.store.upsert_node(node)
        from app.models import Edge

        ctx.store.add_edge(
            Edge(
                _id=new_id("edge"),
                source_id=root_id,
                target_id=cid,
                project_id=ctx.project_id,
            )
        )
        created.append(cid)
    return {"root_id": root_id, "concept_ids": created}
