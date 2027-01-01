# Testing and CI

> **Dock turn transport:** [2811_changelog.md](./2811_changelog.md) — no `livekit` marker; HTTP/SSE tests for `POST /api/conversation/turn/stream`.

> **Canon:** [06-workflows.md](./06-workflows.md), [04-agent-orchestration.md](./04-agent-orchestration.md), [09-phasing.md](./09-phasing.md). **Goal:** Every **deterministic tool**, **worker agent**, **feature**, and **user workflow** has explicit **unit**, **integration**, and (where applicable) **end-to-end** coverage before a phase exit.

v1 pytest suites live on git tag **`v1`** only. On `main`, `backend/tests/{unit,integration,e2e}` target composable tools and workflows—no orchestrator monolith gates.

---

## 1. Test layers

| Layer | Scope | External deps | Default `uv run pytest`? |
|-------|--------|---------------|---------------------------|
| **Unit** | Single function/module: tools, guards, parsers, dock queue, checkpoint I/O, pure graph helpers | None (in-memory Mongo mock or `mongomock` / testcontainers opt-in) | **Yes** |
| **Integration** | Agent subgraph + real Mongo test DB + **live** `get_chains()` per `backend/.env.test` | MongoDB + Colab gateway URL in `.env.test` | **Yes** |
| **End-to-end (API)** | REST `thread_id` full turns: supervisor → worker → tools → Mongo; no browser | Mongo + headless LangGraph | **Yes** |
| **End-to-end (product)** | Voice/UI: LiveKit, dock streams, canvas actions (W12), project switch | Local stack + optional Playwright | **Phase 2+**; CI smoke subset |

**Rule:** Deterministic **tools** must have **unit tests with no LLM mock inside the tool**—only the agent layer mocks or calls remote vLLM.

---

## 2. Repository layout (v2 target)

```
me-mex/
  backend/
    pytest.ini
    tests/
      conftest.py              # fixtures: db, project, thread_id, checkpoint tmp dir
      unit/
        tools/                 # one module per tool group (04 §6)
        graph/                 # immutable guards, edge rules, staging I/O
        bootstrap/               # notes → JSONL parser
        checkpoints/             # JSON round-trip
      integration/
        agents/                  # per worker: Conversation, Gist, IntraDoc, …
        decision/                # DecisionScorer + gateway (vllm marker)
        dock_stream/             # conversation stream SSE (`turn_end`)
      e2e/
        workflows/               # one file per 06 workflow (P0, P1, W2–W12)
        anti_patterns/           # 06 §11 — must fail if violated
      fixtures/
        graphs/                  # small seeded Mongo JSON
        llm/                     # recorded tool-call transcripts
  frontend/
    tests/                       # Vitest/RTL: dock, filters, canvas structure-key
  voice_worker/
    tests/                       # LiveKit voice worker smoke (Phase 2)
```

**Naming:** `test_<tool_name>.py`, `test_agent_<worker>.py`, `test_workflow_<id>.py` (e.g. `test_workflow_w2_gist_inquiry.py`).

---

## 3. Coverage requirements by artifact

### 3.1 Deterministic tools ([04 §6](./04-agent-orchestration.md#6-deterministic-tools))

**Unit (each tool, happy + guard paths):**

| Group | Minimum cases |
|-------|----------------|
| Gist & scratch | create/update ROOT, attach URI, note/todo, promote ToDo |
| Intra-doc | fetch text fixture; staging upsert/edit; commit under `root_id`; **no** LLM in tool |
| Link | ROOT↔INSIGHT only default; highlight; embedding query with fixed vector |
| Reorg | preview diff shape; apply plan; split/relocate; illegal immutable write → `ImmutableNodeViolation` |
| Project | `update_project_scope` |
| Dock | `enqueue_pending_approval`, `list_pending_approvals` ordering |
| Job chains | `test_job_chain`, `test_job_chain_resolve`, materializer same-turn defer wiring; **unit** `test_job_chain_scheduler` (pending → done + root materialization); **llm** `test_live_job_chain_dock` (dock SSE pending + `blocked_by` running gist) |

**Contract:** Calling a tool twice with same args → same Mongo state (idempotent where spec says so).

### 3.2 Worker agents ([04 §5.1](./04-agent-orchestration.md#51-worker-agents-model-work--tools))

**Integration (per agent):**

| Agent | Prove |
|-------|--------|
| **Supervisor** | Routes P1, W2, W3, W4, W5, W11 utterances to correct worker (table [04 §8](./04-agent-orchestration.md#8-supervisor-routing-intent--agent)) |
| **Conversation** | Summary/gist talk **no** ROOT without explicit persist |
| **GistWorker** | Direct explicit gist commit → ROOT; summary request → `gist` approval; approve → ROOT + optional source URI |
| Source gist | Short summary request with URL in any custom-field value → fetch exact source, brief completion acknowledgement, reviewable approval; no ROOT before approval |
| Voice routing resilience | Committed-scope prompt contract (`test_route_intent_heuristics`); live supervisor routing (`test_live_source_reference_routing`, `test_supervisor_routing`); supervisor invoke failure → conversation (`supervisor_route_on_invoke_failure` unit) |
| Job controls | Pause/resume/cancel/remove work through both job API and Supervisor-selected `job_control` |
| Approval result flow | Each approval type returns a natural acknowledgement; graph-write events refresh graph state |
| Custom fields | Mute toggles reset the textarea while preserving submitted fields for the just-sent turn |
| **IntraDocWorker** | Live extract with mocked fetch only (`test_live_gist_worker_fetch` intradoc case) → staging → commit after interrupt approve |
| **LinkPlaceWorker** | DecisionScorer frontier keys = full vector; enqueue only; edges after approve |
| **ReorgRecommend / Apply** | Preview → apply; no v1 cascade |
| **RetrievalWorker** | BFS hop mock scorer; `highlight_nodes` |
| **ProjectScopeWorker** | Incomplete scope → no graph writes; complete → `update_project_scope` |
| Scope revision | ProjectScope structured output chooses incremental correction vs full replace; pending proposal is the baseline when present |

### 3.3 Features / UX contracts ([02](./02-user-experience.md))

| Feature | Test type |
|---------|-----------|
| Recommendations **initiate only** | E2E: tap nudge → preview, **no** Mongo until approve |
| `custom_fields` override STT | Integration: dock turn + Supervisor (`route_intent`); fields on `turn_context` only |
| Dock job status from `jobs` + custom stream | Integration LangGraph |
| Canvas delete (W12) | E2E API + optional Playwright |
| Structure-key layout | Frontend unit: layout not called on selection-only |
| Scope visible in dock | Component/e2e Phase 2 |

### 3.4 Models ([05](./05-models-and-runtime.md))

| Component | Tests |
|-----------|--------|
| Bootstrap parser | Unit: robotics three files → JSONL rows; held-out split reproducible |
| DecisionScorer | Integration `-m scorer`: output keys = 100% frontier ids |
| Reranker eval | Script/test: ranking metric on held-out bootstrap (optional gate) [00 §9](./00-vision-and-principles.md) |
| Checkpoint JSON | Unit: save/load `thread_id`, resume after interrupt |

### 3.5 Voice three-plane ([04 §12.11–12.13](./04-agent-orchestration.md))

Marker **`dock_turn_plane`** (default CI; HTTP/SSE only, no LiveKit room).

| Contract | Test module |
|----------|-------------|
| Local STT upload route | `test_stt_transcribe_route.py` (mock `local_stt`; optional live skip) |
| `transcribeAudio` → local API | `frontend/tests/dockTurnClient.test.ts` |
| Conversation no tools on voice | `test_conversation_turn_stream.py` |
| Async dispatch off hot path | `test_turn_dispatch_enqueued.py` |
| Dispatched source jobs use Conversation interim acks (no source URLs in prompt; no speculative paper claims in reply); normal Conversation receives only completed source results and no source-URL fields | `test_dock_turn_source_gist_flow.py`, `test_conversation_turn_stream.py`, `test_session_briefing.py` |
| Chit-chat skips worker | `test_dock_turn_chit_chat_no_graph.py` |
| Briefing API | `test_session_briefing_api.py` |
| Reorg resume (no legacy turn graph) | `test_agent_resume_route.py` |

**Test taxonomy:** HTTP e2e uses `dock_turn_http.post_conversation_turn_stream` (same as the UI). `integration/dock_stream/` exercises the conversation stream SSE. Subsystem tests call `resolve_turn_route` / `route_intent` directly—the same code `turn.graph` uses. See [agents-module-map.md](./agents-module-map.md).
| Background source gist is acknowledged, then becomes a brief follow-up plus Review/Approve ROOT proposal | `test_dock_turn_source_gist_flow.py`, `test_session_plane_gist_followup.py` |
| WorkflowAgent metadata | `test_workflow_agent.py` |
| §12.13 surface | `test_dock_turn_spec_invariants.py` |
| W9 voice path | `test_workflow_w9_voice_summary.py` |

---

## 4. Workflow test matrix ([06](./06-workflows.md))

Every workflow row **must** have at least one **e2e** test (REST Phase 1; + voice Phase 2). Anti-patterns **must** have dedicated tests that assert forbidden behavior does not occur.

| ID | E2E file (target) | Phase 1 (REST) | Phase 2 (+ voice/LiveKit) |
|----|-------------------|----------------|---------------------------|
| §0 | `test_recommendations_initiate_only.py` | Required | + dock tap |
| P0 | `test_workflow_p0_create_project.py` | Required | UI smoke |
| Scope onboarding | `test_workflow_project_scope.py` | Mock multi-turn | LiveKit |
| W2 | `test_workflow_w2_gist_inquiry.py` | Required | Required |
| W3a/b/c | `test_workflow_w3_deep_read_*.py` | Required | Required |
| W4 | `test_workflow_w4_link.py` | Required | Required |
| W5 | `test_workflow_w5_reorg.py` | Required | Required |
| W6 | `test_workflow_w6_note_todo.py` | Required | Optional voice |
| W7 | `test_workflow_w7_rich_commit.py` | Required | Required |
| W8 | `test_workflow_w8_muted_browsing.py` | N/A | Required |
| W9 | `test_workflow_w9_summary_only.py` | Required | Required |
| W11 | `test_workflow_w11_retrieval.py` | Required | Required |
| W12 | `test_workflow_w12_canvas_edit.py` | API delete + nudge | UI + nudge |
| §11 | `tests/e2e/anti_patterns/` | **Required suite** | Same |

---

## 5. Fixtures and markers

| Fixture | Purpose |
|---------|---------|
| `empty_project` | P0/P1 |
| `robotics_seed_graph` | W4/W5/W11 (small import or hand-built) |
| `tmpdir_checkpoint` | JSON checkpointer dir per test |
| `colab_markers.LLM` / `LLM_AND_SCORER` | Standard `pytestmark` lists in `backend/tests/colab_markers.py` for Colab-backed tests |
| `recorded_intra_doc_chunks` | IntraDoc without live LLM |

**pytest markers** (extend `pytest.ini`):

| Marker | Meaning |
|--------|---------|
| `scorer` | Needs live Colab gateway `decision/score` reranker (`DECISION_SCORER_MODE=live`) |
| `mongodb` | Needs real Mongo (testcontainers or local `me_mex_test`) |
| `livekit` | Phase 2 worker + room |
| `llm` | Hits live Colab chat (supervisor, conversation, gist/intradoc chains, dock `/api/conversation/turn/stream`) when `.env.test` is live |
| `slow` | Long intra-doc extract |

**Test env:** `conftest.py` sets `TESTING=1` → `config.py` loads **`backend/.env.test`**. That file is the only source of truth for `CHAT_LLM_MODE`, `DECISION_SCORER_MODE`, and `COLAB_INFERENCE_BASE_URL`. Do not override those in conftest.

Default gate: `uv run pytest` from repo root with **pytest-xdist** `-n auto --dist=loadgroup` — **no marker exclusions**. Each run writes **per-test timing** to `backend/reports/pytest/timings-last.{json,csv}` and JUnit to `backend/reports/pytest/junit-last.xml`. Summarize slow tests: `uv run python backend/scripts/summarize_pytest_timings.py` (add `-n 0` for the full list). Colab-backed tests (`scorer`, `llm`, `slow`, etc.) and local-only tests run in the same invocation when `backend/.env.test` has `CHAT_LLM_MODE=live` and `COLAB_INFERENCE_BASE_URL` set. Each xdist worker gets its own Mongo database (`test-me-mex-gw0`, …), checkpoint directory (`backend/data/pytest_runtime/gw0/checkpoints`, …), and trace directories under the same `pytest_runtime` tree. Override worker count: `uv run pytest -n 4`.

**Agents / CI:** Always use the full default gate above — **live LLMs via `.env.test`, no `-m "not llm"` (or other exclusions)**. Agents must not treat marker-skipped runs as verification; pytest markers exist for occasional human debugging only when the owner explicitly requests it. Do **not** pass `-n0` to debug unless reproducing a single test; serial mode hides cross-worker checkpoint/log races. See **`.agents/rules/cortex-os.md`** Me-Mex §3.

---

## 6. Test pipeline (required)

| Stage | Command / action | Gate |
|-------|------------------|------|
| **Lint / typecheck** | ruff + mypy (or project standard) on `backend/`, `voice_worker/`; `python backend/scripts/check_test_llm_bypass.py` when `CHAT_LLM_MODE=live` | Required |
| **Backend** | `uv run pytest` from repo root (Mongo + Colab per `.env.test`) | Required |
| **Frontend** | `npm test` (dock + canvas utils) | Required (Phase 2+) |
| **Decision eval** | `uv run pytest backend/tests/integration/decision -m scorer -n 0` | **Phase 1 exit** |
| **LiveKit / Playwright** | `-m livekit` or browser smokes | Phase 2+ |

Do **not** treat a phase as complete if any workflow in [§4](#4-workflow-test-matrix-06) lacks a passing test for that phase.

**Coverage:** Track line coverage on `app/tools/` and worker agents; **target ≥ 90%** on tools and guards; **100%** of tools listed in [04 §6](./04-agent-orchestration.md#6-deterministic-tools) must have at least one unit test file before Phase 1 exit.

---

## 7. Phase gates (testing)

| Phase | Testing exit |
|-------|----------------|
| **1** | All tools unit-tested; W2–W4, W7, W3 commit, W6, W9, W11a e2e REST; anti-pattern suite green; bootstrap reranker eval / gateway smoke; integration agents use **live** `get_chains()` per `backend/.env.test` (see §10) |
| **2** | All workflows e2e including P1, W8, W12; LiveKit smoke; dock stream assertions; frontend tests for dock/canvas |
| **3** | Import pipeline tests; imported graph obeys [03](./03-graph-and-memory.md) invariants |
| **4** | `decision_traces` append tests on accept/correct |
| **5** | [07 §6](./07-performance-and-observability.md#6-load--acceptance-scenarios) load tests; soak multi-project |

---

## 8. What v1 tests are not

Do **not** use passing v1 tests as proof of v2 behavior:

- Monolithic orchestrator / ingest throughput / auto-reorg cascade
- `subgraph_expansion` generative hops
- v1 domain pills / multi-edge-type assumptions

When porting a v1 test, **rewrite** against [06](./06-workflows.md) and [04 §6](./04-agent-orchestration.md#6-deterministic-tools) or delete.

---

## 10. LLM bypass policy (`CHAT_LLM_MODE=live`)

When `backend/.env.test` sets `CHAT_LLM_MODE=live` (default in [`.env.test.example`](../backend/.env.test.example)):

- Agent tests must call the real stack: `resolve_turn_route_async` → `route_intent` → `get_chains()` → Colab.
- **Forbidden:** `monkeypatch` on `resolve_turn_route_async`, `astream_conversation_utterance`, `get_chains` (on `@pytest.mark.llm` tests), importing `tests.support.llm_doubles` in live-marked modules, fake supervisor `RunnableLambda`, or skipping workers on dock turns that claim to validate routing.
- **Allowed:** fetch/trafilatura mocks at the tool boundary; pure unit tests on materializers, `job_chain_resolve`, and `prepare_supervisor_fields` / dispatch policy (no post-Supervisor plan rewrites).
- **Enforcement:** `backend/tests/pytest_llm_bypass_guard.py` (collection + runtime) and `backend/scripts/check_test_llm_bypass.py` (CI). The same script requires `llm` / `scorer` markers on any test that posts to agent turn endpoints, calls `route_intent` / `get_chains()`, or runs the live retrieval worker (`scan_colab_markers` in `llm_bypass_scan.py`). Deterministic LLM doubles live in `backend/tests/support/llm_doubles.py` (opt-in fixtures such as `stub_chains`); `app/` always calls live gateway/scorer.

### Routing-turn logs (pytest)

Default pytest sets `ROUTING_TURN_LOG_ENABLED=false`, `LLM_TRACE_LOG_ENABLED=false`, and per-worker ledger/trace dirs under `backend/data/pytest_runtime/` (see `tests/_parallel_env.py`). Training export filters `provenance=test`. Unit tests: `test_routing_turn_logger.py`, `test_llm_tracer_turn_context.py`, `test_llm_task_catalog.py`, `test_training_export.py`.

### Coverage migration (job chain)

| Former stub (`test_job_chain_pending`) | Replacement |
|----------------------------------------|-------------|
| `test_dock_turn_creates_pending_link_while_gist_running` | `test_live_job_chain_dock::test_live_second_turn_reminder_while_gist_running_creates_pending_link` (trace 07 text) |
| `test_same_turn_dispatch_tasks_creates_running_gist_and_pending_link` | `test_live_job_chain_dock::test_live_first_turn_summary_and_genesis_creates_gist_plus_pending_link` (trace 05 text) |
| `test_follow_up_link_after_running_gist_creates_pending_without_paper_root` | Same second-turn test (no retrieval job; pending `blocked_by` running gist) |
| `test_pending_link_auto_starts_when_gist_finishes` | `test_job_chain_scheduler::test_pending_link_auto_starts_when_gist_finishes` |

**Chaining matrix (unit + live):** `test_dispatch_materializer` (explicit `defer` / `after_*` on chained tasks; `chain_plan_incomplete` when missing), `test_job_chain_resolve`, `test_resolve_chain_blockers`, `test_job_chain_pairs`, `test_job_chain_scheduler` (gist and intradoc predecessors), `test_live_supervisor_raw` (**raw** `invoke_supervisor_route`), `test_live_supervisor_project_scope_routing` (scope/retrieval without utterance overrides), `test_live_supervisor_chaining` (full `route_intent` smoke), `test_live_job_chain_dock`. **Multi-job thread DAG isolation:** same-turn registry + scoped `after_affinity_keys` (`test_resolve_chain_blockers`).

**PR rule:** Do not delete bypass tests without a row above (or equivalent) still asserting the same behavior.

---

## 9. Maintaining this document

When adding a tool, agent, or workflow in spec:

1. Add a row to [§4](#4-workflow-test-matrix-06) or [§3](#3-coverage-requirements-by-artifact).
2. Implement the test **in the same change** as the feature (or TDD first).
3. Update [09-phasing.md](./09-phasing.md) phase exit if gates change.
