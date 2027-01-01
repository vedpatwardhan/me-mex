"""Stable task ids and metadata for every production LLM ``caller`` string."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal


@dataclass(frozen=True)
class LLMTaskSpec:
    task_id: str
    response_kind: Literal["structured", "text"]
    response_schema: str | None
    prompt_template_ids: tuple[str, ...]


# Keys are exact ``caller`` strings passed to the gateway (see chains.py and call sites).
_TASK_BY_CALLER: dict[str, LLMTaskSpec] = {
    "Supervisor.classify": LLMTaskSpec(
        "supervisor.route",
        "structured",
        "SupervisorPlan",
        ("worker_route",),
    ),
    "Conversation": LLMTaskSpec(
        "conversation.reply",
        "text",
        None,
        ("conversation",),
    ),
    "Gist.summarize": LLMTaskSpec(
        "gist.summarize",
        "text",
        None,
        ("gist_summarize",),
    ),
    "Gist.finalize": LLMTaskSpec(
        "gist.finalize",
        "structured",
        "GistRootPayload",
        ("gist_finalize",),
    ),
    "Gist.revise": LLMTaskSpec(
        "gist.revise",
        "structured",
        "GistRootPayload",
        ("gist_revise",),
    ),
    "ProjectScope": LLMTaskSpec(
        "project_scope.save",
        "structured",
        "ProjectScopeResult",
        ("project_scope",),
    ),
    "Ingest.structure": LLMTaskSpec(
        "ingest.structure",
        "structured",
        "DocumentSectionSelection",
        ("document_structure",),
    ),
    "Retrieval.summary": LLMTaskSpec(
        "retrieval.summary",
        "text",
        None,
        ("conversation",),
    ),
    "Intradoc.extract": LLMTaskSpec(
        "intradoc.extract",
        "structured",
        "PassageExtractResult",
        ("intradoc_extract_passage",),
    ),
    "Intradoc.consolidate": LLMTaskSpec(
        "intradoc.consolidate",
        "structured",
        "ConsolidateResult",
        ("intradoc_consolidate",),
    ),
    "Intradoc.revise": LLMTaskSpec(
        "intradoc.revise",
        "structured",
        "IntradocRevisePayload",
        ("intradoc_revise",),
    ),
    "reference_structure": LLMTaskSpec(
        "reference.structure",
        "structured",
        "ReferenceResolutionResult",
        ("reference_structure",),
    ),
}

_REORG_PARTITION_PREFIX = "reorg.partition."
_REORG_PARTITION_SPEC = LLMTaskSpec(
    "reorg.partition",
    "structured",
    "ReorgPartitionPayload",
    ("graph_reorg_partition",),
)


def lookup_task_spec(caller: str) -> LLMTaskSpec:
    """Resolve catalog entry for a gateway caller (unknown callers get a generic slug)."""
    key = (caller or "").strip()
    if key in _TASK_BY_CALLER:
        return _TASK_BY_CALLER[key]
    if key.startswith(_REORG_PARTITION_PREFIX):
        return _REORG_PARTITION_SPEC
    slug = key.replace(".", "_").lower() if key else "unknown"
    return LLMTaskSpec(slug, "text", None, ())


def known_caller_strings() -> frozenset[str]:
    """Callers that must have explicit catalog entries (unit gate)."""
    return frozenset(_TASK_BY_CALLER.keys())
