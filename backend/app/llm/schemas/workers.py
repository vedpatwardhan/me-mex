"""Supervisor worker kinds and per-worker ``intent`` literals.

Graph routing model (immutable vs mutable)
==========================================

The knowledge graph has **immutable** nodes (ROOT papers, CONCEPT_I from intradoc)
and **mutable** nodes (CONCEPT_M hubs, NOTE, TODO). The Supervisor must pick
``worker`` + ``intent`` from **node kind and neighborhood**, not from casual wording.

**Gist-only ROOT (immutable)** — A ``ROOT`` with **no** ``CONCEPT_I`` neighbors is a
paper summary only (gist text on the ROOT). All create/update/delete for that
paper node use the **gist** worker.

**Intradoc ROOT / concepts (immutable)** — A ``ROOT`` that **has** ``CONCEPT_I``
children is an intradoc anchor; each ``CONCEPT_I`` under a paper is part of the
deep-read graph. Creating a new intradoc graph, revising the ROOT title/body when
it is an intradoc anchor, or editing/deleting ``CONCEPT_I`` nodes uses the
**intradoc** worker (one concept via ``target_id``, or all concepts under a ROOT
when deleting with only ``root_id``).

**Mutable nodes** — ``CONCEPT_M``, ``NOTE``, and ``TODO`` can be created, edited,
or removed with **reorg** ``create_mutable`` / ``update_mutable`` /
``delete_mutable``. Hub-split previews and applying them use ``propose_reorg`` and
``approve_reorg`` on the same worker.

**Links** — Edge placement and edge notes only (**link** worker). Never use link
intents to change gist text, intradoc concepts, or mutable node bodies.

Canonical prose for the Supervisor prompt lives in ``INTENT_DESCRIPTIONS`` and
``format_worker_route_intent_guide()`` below; keep ``worker_route.md`` in sync via
the ``{{ intent_guide }}`` placeholder.
"""

from __future__ import annotations

from typing import Literal, get_args

WorkerName = Literal[
    "conversation",
    "gist",
    "intradoc",
    "link",
    "reorg",
    "retrieval",
    "project_scope",
    "job_control",
]

# --- Intent literals (must match keys in INTENT_DESCRIPTIONS) ---

ConversationIntent = Literal["conversation",]
GistIntent = Literal[
    "create_gist",
    "update_gist",
    "delete_gist",
]
IntradocIntent = Literal[
    "create_intradoc",
    "update_intradoc",
    "delete_intradoc",
]
LinkIntent = Literal[
    "create_link",
    "propose_link",
    "delete_link",
    "update_link",
]
ReorgIntent = Literal[
    "propose_reorg",
    "approve_reorg",
    "create_mutable",
    "update_mutable",
    "delete_mutable",
]
RetrievalIntent = Literal["query_related",]
ProjectScopeIntent = Literal["save_scope", "update_scope"]
PROJECT_SCOPE_DISPATCH_INTENTS = frozenset({"save_scope", "update_scope"})
JobControlIntent = Literal[
    "job_status",
    "pause_job",
    "resume_job",
    "cancel_job",
    "delete_job",
    "run_job",
]

WorkerIntent = (
    ConversationIntent
    | GistIntent
    | IntradocIntent
    | LinkIntent
    | ReorgIntent
    | RetrievalIntent
    | ProjectScopeIntent
    | JobControlIntent
)

INTENTS_BY_WORKER: dict[str, tuple[str, ...]] = {
    "conversation": get_args(ConversationIntent),
    "gist": get_args(GistIntent),
    "intradoc": get_args(IntradocIntent),
    "link": get_args(LinkIntent),
    "reorg": get_args(ReorgIntent),
    "retrieval": get_args(RetrievalIntent),
    "project_scope": get_args(ProjectScopeIntent),
    "job_control": get_args(JobControlIntent),
}

# Per-intent descriptions (rendered into the Supervisor system prompt via ``intent_guide``).
INTENT_DESCRIPTIONS: dict[str, dict[str, str]] = {
    "conversation": {
        "conversation": (
            "Exactly one ``dispatch=false`` ``reply`` per plan; never specialist-only ``tasks``."
        ),
    },
    "gist": {
        "create_gist": (
            "URL ⇒ ``source_field`` + ``source_reference``; title/gist commit ⇒ ``title`` + ``content`` "
            "(body) on row, no source fields + conversation."
        ),
        "update_gist": ("Edit gist-only ROOT title/body."),
        "delete_gist": ("Delete gist-only ROOT."),
    },
    "intradoc": {
        "create_intradoc": ("Deep read URL or paste anchor (#6) + conversation."),
        "update_intradoc": ("Revise via ``target_id``."),
        "delete_intradoc": ("Delete concepts or intradoc ROOT."),
    },
    "link": {
        "create_link": (
            "Hubs ``target_ids`` only; ROOT on ``root_id`` or omit when ``defer`` after gist (#8). "
            "Genesis ⇒ ``target_ids`` = ``symbols.genesis`` only."
        ),
        "propose_link": (
            "Score placement after ingest: ``defer`` + ``after_affinity_keys`` on gist/intradoc; "
            "omit ``root_id`` and ``target_ids`` until predecessor completes."
        ),
        "delete_link": ("Remove edge."),
        "update_link": ("Edge metadata."),
    },
    "reorg": {
        "propose_reorg": ("Hub split preview + conversation."),
        "approve_reorg": ("Apply preview; ``target_id`` = ``approval_id``."),
        "create_mutable": (
            "``create todo:`` ⇒ ``node_kind`` TODO + ``title`` + conversation—no ``target_id``."
        ),
        "update_mutable": ("Edit mutable; ``target_id`` required."),
        "delete_mutable": ("Remove mutable; ``target_id`` required."),
    },
    "retrieval": {
        "query_related": ("Committed scope relate/find queries (#1) + conversation."),
    },
    "project_scope": {
        "save_scope": ("Scope define/edit (#4) + conversation; ``content`` = user text."),
        "update_scope": ("Do not use—plan ``save_scope`` instead for all scope worker dispatches."),
    },
    "job_control": {
        "job_status": ("Status only; usually ``dispatch=false``."),
        "pause_job": ("``target_id`` = ``job_id``."),
        "resume_job": ("``target_id`` = ``job_id``."),
        "cancel_job": ("``target_id`` = ``job_id``."),
        "delete_job": ("``target_id`` = ``job_id``."),
        "run_job": ("``target_id`` = ``job_id``."),
    },
}

WORKER_ROLE_SUMMARIES: dict[str, str] = {
    "conversation": "Dialogue only; no graph writes.",
    "gist": "Gist-only ROOT papers (immutable, no CONCEPT_I children).",
    "intradoc": "Immutable intradoc ROOT + CONCEPT_I concepts under papers.",
    "link": "Edges between nodes; not node body edits.",
    "reorg": "Mutable nodes (CONCEPT_M, NOTE, TODO) and hub-split lifecycle.",
    "retrieval": "Read-only graph traversal and highlights.",
    "project_scope": "Project introduction / scope persistence.",
    "job_control": "Dock job status queries and per-verb control (one intent per action).",
}

INGEST_SOURCE_INTENTS = frozenset({"create_gist", "create_intradoc"})
# Preview-only on the dock turn; graph writes (mutables, approve_reorg) use background jobs.
REORG_SYNC_INTENTS = frozenset({"propose_reorg"})

# Sync on the dock turn (same pattern as ``REORG_SYNC_INTENTS``).
JOB_CONTROL_MUTATE_INTENTS = frozenset(
    {"pause_job", "resume_job", "cancel_job", "delete_job", "run_job"}
)

ScopeRevisionMode = Literal["incremental", "replace"]
JobAction = Literal["pause", "resume", "cancel", "delete", "run"]

# Map Supervisor intent → runtime verb for ``job_runtime.control_job``.
INTENT_TO_JOB_ACTION: dict[str, JobAction] = {
    "pause_job": "pause",
    "resume_job": "resume",
    "cancel_job": "cancel",
    "delete_job": "delete",
    "run_job": "run",
}


def job_action_for_intent(intent: str) -> JobAction | None:
    """Runtime job verb for a ``job_control`` mutate intent, or None for ``job_status``."""
    return INTENT_TO_JOB_ACTION.get(intent)  # type: ignore[return-value]


def format_worker_route_intent_guide() -> str:
    """Markdown block for ``worker_route.md`` (``{{ intent_guide }}``)."""
    lines = [
        "### Intent index (routing policy: **Common failures #1–12** above)",
        "",
        "- Specialist + conversation row every dispatch; precedence and field mechanics below.",
        "",
        "### Workers and intents",
        "",
    ]
    order = [
        "conversation",
        "gist",
        "intradoc",
        "link",
        "reorg",
        "retrieval",
        "project_scope",
        "job_control",
    ]
    for worker in order:
        summary = WORKER_ROLE_SUMMARIES.get(worker, "")
        lines.append(f"**{worker}** — {summary}")
        descs = INTENT_DESCRIPTIONS.get(worker, {})
        for intent in INTENTS_BY_WORKER.get(worker, ()):
            text = descs.get(intent, "")
            lines.append(f"- `{intent}`: {text}")
        lines.append("")
    return "\n".join(lines).rstrip()
