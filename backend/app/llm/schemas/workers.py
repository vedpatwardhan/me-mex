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
ProjectScopeIntent = Literal["save_scope",]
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

# Per-intent descriptions (also rendered into the Supervisor system prompt).
INTENT_DESCRIPTIONS: dict[str, dict[str, str]] = {
    "conversation": {
        "conversation": (
            "**Required on every plan:** exactly one row with ``dispatch=false`` and a non-empty "
            "``reply`` brief. Delegates user-visible text to the Conversation layer. No graph "
            "writes. When any specialist row is present (gist, retrieval, …), still include this "
            "row in ``tasks``—never emit specialist-only ``tasks``."
        ),
    },
    "gist": {
        "create_gist": (
            "Create or commit a gist-only ROOT: summarize a supplied source (URL, field, or "
            "raw_text) **or** commit gist title/body the user already provided (``custom_fields`` "
            "``title`` + ``gist``). Use ``dispatch=true``. Always pair with the mandatory "
            "``conversation`` row in ``tasks``. Only when the ROOT has **no** CONCEPT_I children. "
            "Do not dispatch when project scope is unset. For title/body commits, set ``title`` / "
            "``content`` from ``custom_fields``—do not ask for a URL instead."
        ),
        "update_gist": (
            "Revise title or gist body on a gist-only ROOT (no CONCEPT_I neighbors). If the "
            "ROOT already has intradoc concepts, use intradoc ``update_intradoc`` instead."
        ),
        "delete_gist": (
            "Remove a gist-only ROOT (no attached CONCEPT_I). Store policy may require the "
            "ROOT to be isolated from the rest of the graph. Do not use for CONCEPT_I nodes."
        ),
    },
    "intradoc": {
        "create_intradoc": (
            "Deep-read and commit CONCEPT_I under a paper ROOT. **Deep read** / **pasted "
            "excerpt** with ``custom_fields.raw_text`` → this intent, not gist. When "
            "``planning_contract.intradoc_raw_text_anchor`` is present, set ``root_id`` to "
            "that id; ``source_field`` and ``source_reference`` must be null (never "
            "``source_field``: ``raw_text`` or excerpt text in ``source_reference``). Do not "
            "dispatch when project scope is unset."
        ),
        "update_intradoc": (
            "Revise title/description on a CONCEPT_I (``target_id``) or on a ROOT that already "
            "has CONCEPT_I children (intradoc anchor). Worker applies an LLM revise from the "
            "user utterance—do not paste final body into ``content``. Do not use gist "
            "``update_gist`` for those ROOTs."
        ),
        "delete_intradoc": (
            "Remove immutable intradoc nodes: one CONCEPT_I (``target_id``) or **all** "
            "CONCEPT_I under a ROOT when ``root_id`` is set without a single concept target."
        ),
    },
    "link": {
        "create_link": (
            "Connect a source ROOT (``root_id`` from ``routing_hints.focus_root`` / "
            "``current_source`` when the user says it/this paper) to destination hubs only "
            "(``target_ids`` — never list ``root_id`` there; do not dump all "
            "``resolved_refs.node_ids``). Destinations from ``link_target_rows`` / "
            "``resolved_refs.symbols`` (e.g. Genesis). After ingest in the same turn, set "
            "``defer=true`` and ``after_affinity_keys`` or ``after_job_ids``. Does not change "
            "node bodies."
        ),
        "delete_link": ("Remove a graph edge (``target_id`` or edge id / ROOT+target pair)."),
        "update_link": ("Change an edge note or lightweight link metadata between existing nodes."),
    },
    "reorg": {
        "propose_reorg": (
            "Preview splitting one crowded hub from ``reorg_hub_candidates``; set ``target_id`` "
            "to that hub's id (one task row per hub). Queues dock approval — no immediate "
            "graph write."
        ),
        "approve_reorg": (
            "Apply a pending reorg preview the user confirmed (``target_id`` = "
            "``approval_id`` from session or recommendations dock)."
        ),
        "create_mutable": (
            "Add a mutable graph node (CONCEPT_M hub, NOTE, or TODO). Notes and todos are "
            "the same product surface; prefer this intent for either."
        ),
        "update_mutable": (
            "Edit title/body of a mutable node (CONCEPT_M, NOTE, TODO); ``target_id`` required."
        ),
        "delete_mutable": (
            "Remove a mutable node (CONCEPT_M, NOTE, TODO); ``target_id`` required."
        ),
    },
    "retrieval": {
        "query_related": (
            "Required when the user asks what **relates to** / is **connected to** a topic in "
            "the **knowledge graph**. ``dispatch=true``; set ``content`` to the query phrase. "
            "Do not answer by paraphrasing **project scope** introduction text or "
            "``completed_worker_results`` without this row. Always include the ``conversation`` "
            "brief row too. No graph writes."
        ),
    },
    "project_scope": {
        "save_scope": (
            "Draft or update the project introduction and auto-commit scope (only intent on "
            "this worker). Required when scope is unset and the user describes project goals "
            "or ``force_project_scope`` is set; also for explicit scope revisions."
        ),
    },
    "job_control": {
        "job_status": (
            "Report what a background job is doing (queue label, worker kind, status). "
            "Usually ``dispatch=false``; optional ``target_id`` = ``job_id`` when the user "
            "names one job among several open jobs."
        ),
        "pause_job": ("Pause a running or resumable background job; ``target_id`` = ``job_id``."),
        "resume_job": ("Resume a paused background job; ``target_id`` = ``job_id``."),
        "cancel_job": (
            "Cancel/stop/abort a background job at the next safe checkpoint (user may say "
            "abort, stop, or cancel the running gist/intradoc); ``target_id`` = ``job_id`` "
            "from ``session_state.active_jobs``."
        ),
        "delete_job": ("Remove a job record from the dock queue; ``target_id`` = ``job_id``."),
        "run_job": ("Start a pending (deferred) background job now; ``target_id`` = ``job_id``."),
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
        "- **Gist-only ROOT** — ROOT with **no** `CONCEPT_I` neighbors → **gist** intents.",
        (
            "- **Intradoc** — ROOT **with** `CONCEPT_I` children, or any **CONCEPT_I** → "
            "**intradoc** intents."
        ),
        (
            "- **Mutable** — `CONCEPT_M`, `NOTE`, `TODO` → **reorg** "
            "`create_mutable` / `update_mutable` / `delete_mutable`."
        ),
        (
            "- **Hub split** — one `propose_reorg` row per `reorg_hub_candidates` id (`target_id` "
            "= hub); then `approve_reorg` (`target_id` = dock `approval_id`)."
        ),
        (
            "- **Scope unset** — no gist/intradoc/link/reorg; first substantive intro → "
            "`save_scope` (`dispatch=true`) + `conversation` row (see scope gate examples)."
        ),
        (
            "- **Pasted excerpt intradoc** — `raw_text` + `intradoc_raw_text_anchor` → "
            "`create_intradoc` with `root_id` only (no URL `source_field`)."
        ),
        (
            "- **New paper + Genesis with other jobs open** — gist for `custom_fields` URL, "
            'deferred link with `after_affinity_keys: ["gist"]` only on same-turn chains; '
            "never copy all `active_jobs` `job_id`s into `after_job_ids`."
        ),
        (
            "- **`dispatch`** — `conversation` row always `dispatch=false`; every worker "
            "action row that should run must have `dispatch=true` (see system prompt table)."
        ),
        (
            "- **Retrieval questions** — graph “what relates to X” → `query_related` + "
            "`conversation` row; never a scope-summary-only plan."
        ),
        (
            "- **Gist commit** — `custom_fields` `title` + `gist` → `create_gist` + "
            "`conversation` row (never gist-only `tasks`)."
        ),
        (
            "- **Gist + Genesis link** — `create_gist` then `create_link` with "
            "`defer=true`, `after_affinity_keys` or `after_job_ids`, `root_id` = paper ROOT "
            "(when known), `target_ids` = hub ids only (e.g. Genesis — not the paper ROOT); "
            "plus `conversation` brief."
        ),
        (
            "- **Pronoun link** — “connect it to Genesis”: `root_id` = `focus_root`; "
            "`target_ids` = Genesis hub id only (not every `resolved_refs.node_ids` entry)."
        ),
        (
            "- **Chitchat during ingest** — running gist/intradoc + user only discusses "
            "focus → `conversation` row only (no second ingest)."
        ),
        "",
        (
            "Never use **link** for concept/ROOT body edits. Never use **gist** on ROOTs that "
            "already have intradoc concepts."
        ),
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
