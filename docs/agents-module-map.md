# Agents module map (production dock path)

One-page index for [`backend/app/agents/`](../backend/app/agents/). **Canonical turn:** `POST /api/conversation/turn/stream` → LangGraph through job dispatch → conversation SSE.

**Removed (do not resurrect):** `graph.py` / `astream_agent_turn`, LiveKit voice worker, `POST /api/agent/turn`, `supervisor_plan_contract`-style second planners.

## Package layout (2026-12-20)

Production code lives in subpackages only (`app/agents/<pkg>/`). Import canonical paths (e.g. `app.agents.dock.dock_graph`). There are **no** flat `app/agents/<module>.py` stubs at the package root (removed 2026-12-20 after import codemod).

| Subpackage | Responsibility |
|------------|----------------|
| [`dock/`](../backend/app/agents/dock/) | HTTP turn orchestration, LangGraph, journal, conversation utterances, post-graph speak |
| [`session/`](../backend/app/agents/session/) | Checkpoint, `build_session_briefing`, session SSE pub/sub |
| [`jobs/`](../backend/app/agents/jobs/) | Job executor, DAG/affinity, graph commits after workers |
| [`routing/`](../backend/app/agents/routing/) | Supervisor routing policy, materializer, reference/source resolution |
| [`workers/`](../backend/app/agents/workers/) | `route_intent` + worker implementations (`workers/__init__.py`) |
| [`hitl/`](../backend/app/agents/hitl/) | Scope proposals, reorg resume, workflow recommendation cards |

## HTTP → modules

| API | Primary modules (canonical import) |
|-----|-------------------------------------|
| `POST /api/conversation/turn/stream` | `dock.conversation_turn` → `dock.dock_graph` → `dock.dock_turn_execute` → `jobs.job_runtime` / `workers`; tokens via `dock.dock_turn_speak` |
| `POST /api/agent/resume` (reorg) | `hitl.approval_resume` |
| `POST /api/agent/turn/revert`, `GET /api/agent/turns` | `dock.turn_journal`, `dock.turn_revert` |
| `GET /api/agent/session/briefing`, session SSE | `session.session_plane`, `session.session_events` |
| Background workers | `jobs.job_runtime.worker_handler` → `workers.*` |

```mermaid
flowchart TB
  routes[routes.py]
  conv[dock.conversation_turn]
  graph[dock.dock_graph]
  exec[dock.dock_turn_execute]
  speak[dock.dock_turn_speak]
  routes --> conv
  conv --> graph --> exec
  conv --> speak
  exec --> job_runtime[jobs.job_runtime]
  job_runtime --> workers
```

## Modules by subpackage

### `agents.dock`

| Module | On dock path | Role |
|--------|--------------|------|
| `conversation_turn.py` | Yes | Turn journal, invoke graph, SSE orchestration |
| `dock_graph.py` | Yes | LangGraph: scope, context, supervisor, edges |
| `dock_turn_execute.py` | Yes | Materialize + dispatch graph nodes |
| `dock_turn_speak.py` | Yes | Post-graph conversation / clarify streaming |
| `dock_turn_state.py` | Yes | LangGraph `DockTurnState` TypedDict |
| `turn_context.py` | Yes | `build_turn_context` for graph node |
| `turn_journal.py` | Yes | Abort, commit, revert ledger |
| `turn_revert.py` | Yes | Effect inverses for revert |
| `conversation_utterance.py` | Yes | Conversation LLM prompts + stream |
| `utterance_facts.py` | Yes | Shared job-status facts for speak layer |

### `agents.routing`

| Module | On dock path | Role |
|--------|--------------|------|
| `turn_dispatch.py` | Yes | `resolve_turn_route`, link normalize, dispatch policy |
| `dispatch_materializer.py` | Yes | Expand `dispatch_tasks` |
| `supervisor_human_payload.py` | Yes | Supervisor user JSON payload |
| `supervisor_routing_budget.py` | Yes | Token floors, `plan_incomplete` |
| `planning_contract.py` | Yes | Prompt-only planning examples |
| `context_preprocessor.py` | Yes | Graph candidates, scope flags |
| `routing_payload.py` | Yes | Structure session context for routing |
| `graph_reference_resolver.py` | Yes | Deterministic node name resolution |
| `source_reference.py` | Yes | URL / field source resolution |

`resolve_turn_route_async` in `turn_dispatch` is a thread-pool wrapper for tests only.

### `agents.session`

| Module | On dock path | Role |
|--------|--------------|------|
| `session_plane.py` | Yes | Checkpoint, briefing, transcript, routing memory |
| `session_events.py` | Yes | SSE pub/sub for job updates |
| `briefing.py` | Yes | `SessionBriefing` TypedDicts (import-cycle hygiene) |

### `agents.jobs`

| Module | On dock path | Role |
|--------|--------------|------|
| `job_runtime.py` | Yes | Job executor, `new_job_id`, `worker_handler` |
| `job_chain.py` | Yes | DAG predecessor / cycle logic |
| `job_chain_resolve.py` | Yes | `blocked_by_job_ids` for chains |
| `job_affinity.py` | Yes | Affinity keys for defer/coalesce |
| `artifact_commit.py` | Yes | Graph writes after worker success |

### `agents.workers`

| Module | On dock path | Role |
|--------|--------------|------|
| `__init__.py` | Yes | `route_intent` + worker implementations |

### `agents.hitl`

| Module | On dock path | Role |
|--------|--------------|------|
| `approval_resume.py` | Yes | Reorg HITL approve handler |
| `scope_proposal.py` | P1 | Scope draft lifecycle |
| `workflow_agent.py` | Jobs | Proactive recommendation cards |

**Not imported by API server:** `app/bootstrap/` (offline training JSONL).

## Test taxonomy

| Layer | How | Example |
|-------|-----|---------|
| HTTP e2e | `dock_turn_http.post_conversation_turn_stream` | `tests/e2e/workflows/` |
| Dock stream | Same HTTP, `integration/dock_stream/` | `test_stream_turn_end.py` |
| Subsystem | Direct `resolve_turn_route` / `route_intent` | `test_live_supervisor_*` |
| Unit | Single module, mocks/stub LLM | `tests/unit/agents/` |

Subsystem tests are **not** legacy—they call the same functions `dock_graph` uses internally.
