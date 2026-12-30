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
            "Required on **every** plan: exactly one ``dispatch=false`` row with a non-empty "
            "``reply`` brief—even when gist/link/intradoc rows are present. Never "
            "gist/link/intradoc-only ``tasks``. For project-focus questions, ``reply`` must "
            "reflect the Project scope text block in the Supervisor system prompt, not a "
            "generic template."
        ),
    },
    "gist": {
        "create_gist": (
            "URL in ``custom_fields`` + summary/overview/“paper field” ⇒ ``create_gist`` with "
            "``source_field`` + ``source_reference`` + conversation; ``dispatch=true``. "
            "Skip when scope gate / ``force_project_scope`` forbids ingest, or when user "
            "only chats while that source is already running in ``active_jobs``."
        ),
        "update_gist": ("Edit gist-only ROOT title/body; not ROOTs with intradoc concepts."),
        "delete_gist": ("Delete isolated gist-only ROOT."),
    },
    "intradoc": {
        "create_intradoc": (
            "Deep-read URLs or non-empty ``custom_fields.raw_text`` on a anchored ROOT; not "
            "summary on one ``paper`` key; paste uses ``root_id`` only—dispatch when "
            "``raw_text`` is already in human JSON."
        ),
        "update_intradoc": (
            "Revise CONCEPT_I or intradoc ROOT via ``target_id``; worker LLM-revises from utterance."
        ),
        "delete_intradoc": ("Delete CONCEPT_I ``target_id`` or all concepts under ``root_id``."),
    },
    "link": {
        "create_link": (
            "``root_id`` → hub ``target_ids``; connect questions ⇒ dispatch; defer via "
            "``after_job_ids`` on the **running** gist from ``active_jobs`` when user reminds "
            "about Genesis; ``after_affinity_keys`` only on **new** gist in the same turn."
        ),
        "delete_link": ("Remove edge; ``target_id`` or edge id."),
        "update_link": ("Update edge note/metadata."),
    },
    "reorg": {
        "propose_reorg": (
            "Preview hub split; ``target_id`` = id from ``reorg_hub_candidates``; "
            "``dispatch=true``; plus conversation row."
        ),
        "approve_reorg": ("Apply approved preview; ``target_id`` = ``approval_id``."),
        "create_mutable": (
            "``create todo:`` ⇒ ``create_mutable`` with ``node_kind`` ``TODO``; "
            "``add a note:`` ⇒ ``NOTE``; hubs ⇒ ``CONCEPT_M``; ``dispatch=true`` + conversation."
        ),
        "update_mutable": ("Edit mutable node; ``target_id`` required."),
        "delete_mutable": ("Remove mutable node; ``target_id`` required."),
    },
    "retrieval": {
        "query_related": (
            "When introduction is set: relate/connected/find queries (even short) ⇒ "
            "``query_related`` + conversation; ``content`` = topic from user text."
        ),
    },
    "project_scope": {
        "save_scope": (
            "All scope define/change (unset or committed): ``save_scope`` + conversation, "
            "``dispatch=true``, ``content`` = user text—not conversation-only scope claims. "
            "Scope gate: no ingest that turn."
        ),
        "update_scope": ("Do not use—plan ``save_scope`` instead for all scope worker dispatches."),
    },
    "job_control": {
        "job_status": ("Report job status; usually ``dispatch=false``."),
        "pause_job": ("Pause job; ``target_id`` = ``job_id``."),
        "resume_job": ("Resume job; ``target_id`` = ``job_id``."),
        "cancel_job": ("Cancel job; ``target_id`` = ``job_id``."),
        "delete_job": ("Delete job record; ``target_id`` = ``job_id``."),
        "run_job": ("Run deferred job; ``target_id`` = ``job_id``."),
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
        "### Routing by node kind",
        "",
        "- URL summary / paper field → gist; any scope text → save_scope (+ conversation); pasted raw_text + ROOT → intradoc (+ conversation).",
        "- Deep read → intradoc; ``create todo:`` → ``create_mutable``.",
        "- Chained ingest+link: ``after_affinity_keys`` on new gist; genesis reminder → **link** on ``after_job_ids``.",
        "- Pasted excerpt: intradoc + ``root_id`` when ``raw_text`` present.",
        "- Active gist + chitchat: conversation-only ``tasks`` (still include the conversation row).",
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
