"""Supervisor plan and materialized route rows (guided JSON)."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

from app.llm.schemas.workers import WorkerIntent, WorkerName

GistIngestMode = Literal["url", "raw_text", "title_body"]
IntradocIngestMode = Literal["url", "raw_text", "anchor_root"]
MutableNodeKind = Literal["TODO", "NOTE", "CONCEPT_M"]


class RouteTask(BaseModel):
    """One row in a Supervisor ``tasks`` list (one specialist or control action)."""

    worker: WorkerName = Field(
        description="Specialist or conversation worker that should run this action.",
    )
    intent: WorkerIntent = Field(
        description=(
            "Action for this row; must be valid for ``worker`` "
            "(see ``app.llm.schemas.workers.INTENTS_BY_WORKER``)."
        ),
    )
    dispatch: bool = Field(
        default=True,
        description=("Whether this task should create or run a dock job (false = plan-only row)."),
    )
    reply: str | None = Field(
        default=None,
        description=(
            "Short user-visible text for conversation-only rows; null when dispatching work."
        ),
    )
    source_field: str | None = Field(
        default=None,
        description=(
            "Exact ``custom_fields`` key holding the source for this task, "
            "when the user picked a field."
        ),
    )
    source_reference: str | None = Field(
        default=None,
        description=("Exact URL or arXiv id from the user for this task; must not be invented."),
    )
    source_error: str | None = Field(
        default=None,
        description="Reserved for downstream validation; Supervisor should leave null.",
    )
    title: str | None = Field(
        default=None,
        description=(
            "Scratch or graph object title when the intent requires "
            "an explicit title from the user."
        ),
    )
    content: str | None = Field(
        default=None,
        description="Note/todo/gist body or other content the user supplied for this task.",
    )
    target_id: str | None = Field(
        default=None,
        description=(
            "Single node id (reorg hub, todo to promote, etc.) or "
            "``job_id`` for job control / status queries."
        ),
    )
    root_id: str | None = Field(
        default=None,
        description=("Source ROOT node id for link placement or gist update on an existing paper."),
    )
    target_ids: list[str] | None = Field(
        default=None,
        description=(
            "Destination graph node ids for link/unlink intents; ids must come from turn context."
        ),
    )
    defer: bool = Field(
        default=False,
        description=(
            "If true, enqueue as pending until predecessors complete or the user runs the job."
        ),
    )
    after_job_ids: list[str] | None = Field(
        default=None,
        description=(
            "This task may start only after these open ``job_id`` values reach a terminal state."
        ),
    )
    after_affinity_keys: list[str] | None = Field(
        default=None,
        description=(
            "Resolve blockers by worker name or dock affinity key "
            "(e.g. gist on a source) when job ids are unknown."
        ),
    )
    node_kind: MutableNodeKind | None = Field(
        default=None,
        description=(
            "For ``create_mutable`` / ``update_mutable``: ``TODO``, ``NOTE``, or ``CONCEPT_M``. "
            "Use ``TODO`` when the user says create todo."
        ),
    )


# Back-compat name used in older tests and docs.
DispatchTask = RouteTask


class SupervisorPlan(BaseModel):
    """Supervisor LLM output for one dock turn: optional chat ``reply`` plus ordered ``tasks``."""

    reply: str | None = Field(
        default=None,
        description=(
            "User-facing chat when the turn needs no specialist jobs (`tasks` empty); "
            "null when work is listed in `tasks`."
        ),
    )
    tasks: list[RouteTask] = Field(
        default_factory=list,
        description="Ordered actions for this turn; one row per job or chained step.",
    )
    source_error: str | None = Field(
        default=None,
        description="Set by Python when routing fails; Supervisor should leave null.",
    )


class WorkerRoute(BaseModel):
    """Single materialized action for dispatch, link normalize, or job snapshots."""

    worker: WorkerName = Field(
        description="Worker that runs this action.",
    )
    intent: WorkerIntent = Field(
        description=(
            "Action for this route; must match ``worker`` (``schemas.workers.INTENTS_BY_WORKER``)."
        ),
    )
    dispatch: bool = Field(
        description="True when this action should create or run a dock job.",
    )
    reply: str | None = Field(
        default=None,
        description="Optional short text on a conversation-only materialized row.",
    )
    source_field: str | None = Field(
        default=None,
        description=(
            "``custom_fields`` key for the selected source on a single-action gist/intradoc route."
        ),
    )
    source_reference: str | None = Field(
        default=None,
        description=(
            "Selected URL or arXiv id on a single-action ingest route; null when using "
            "``source_field`` or other tasks rows."
        ),
    )
    source_error: str | None = Field(
        default=None,
        description=(
            "Set by Python validation after the LLM (e.g. unreadable source); "
            "Supervisor returns null."
        ),
    )
    title: str | None = Field(
        default=None,
        description=(
            "Scratch/graph title when a single-action intent needs "
            "explicit user-provided title text."
        ),
    )
    content: str | None = Field(
        default=None,
        description=(
            "User-provided body text for scratch, gist commit, or similar single-action intents."
        ),
    )
    target_id: str | None = Field(
        default=None,
        description=(
            "Single node or job id for reorg, scratch promote, job_control, "
            "or status on a single-action route."
        ),
    )
    root_id: str | None = Field(
        default=None,
        description="ROOT id for link or gist-update on a single-action route.",
    )
    target_ids: list[str] | None = Field(
        default=None,
        description=("Link destination ids; must match resolved turn context ids."),
    )
    defer: bool = Field(
        default=False,
        description=(
            "Defer the top-level job until ``after_job_ids`` / ``after_affinity_keys`` allow start."
        ),
    )
    after_job_ids: list[str] | None = Field(
        default=None,
        description="Top-level DAG predecessors by concrete open ``job_id``.",
    )
    after_affinity_keys: list[str] | None = Field(
        default=None,
        description=(
            "DAG predecessors resolved via worker/affinity keys when job ids are not named."
        ),
    )
    gist_ingest_mode: GistIngestMode | None = Field(
        default=None,
        description=(
            "Set by Python on materialized create_gist routes: url, raw_text, or title_body."
        ),
    )
    intradoc_ingest_mode: IntradocIngestMode | None = Field(
        default=None,
        description=(
            "Set by Python on materialized create_intradoc routes: url, raw_text, or anchor_root."
        ),
    )
    scope_force_rewrite: bool | None = Field(
        default=None,
        description=(
            "Set by Python on materialized save_scope/update_scope routes when the user forces a full rewrite."
        ),
    )
    node_kind: MutableNodeKind | None = Field(
        default=None,
        description="Mutable node kind for reorg create/update rows; copied from Supervisor task.",
    )
