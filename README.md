# Me-Mex (v2)

> **Dock turn transport:** [docs/2811_changelog.md](./docs/2811_changelog.md) (local STT + HTTP turn stream; Colab = LLM only).

**Me-Mex** is a dock-first **external memory** for research: a MongoDB knowledge graph, LangGraph agents, and human-in-the-loop approvals—so you can gist papers, deep-read into concepts, link ROOTs to hubs, and reorganize topology **without** silent auto-ingest.

The monolithic v1 stack (orchestrator ingest, `/api/chat`) is preserved only on git tag **`v1`** — see [docs/01-v1-baseline.md](./docs/01-v1-baseline.md).

---

## What this repo is (and is not)

| In scope on `main` | Not on `main` / not yet complete |
|--------------------|---------------------------------|
| Workflow-driven writes + explicit approval | URL → auto ingest + link + reorg |
| Deterministic tools + LangGraph workers | v1 `ExecutiveOrchestrator` |
| Headless REST + interactive voice/dock MVP (LiveKit, canvas, HITL) | Formal Phase 2 exit: manual demo sign-off and full voice-workflow parity |
| Agents call live `get_chains()` / `get_decision_scorer()` per `backend/.env.test` | Colab gateway required for default pytest; markers `llm` (chat) and `scorer` (reranker) |

Canon: **[`docs/`](./docs/)** — [docs/README.md](./docs/README.md), [docs/09-phasing.md](./docs/09-phasing.md), [docs/11-testing.md](./docs/11-testing.md).

**Decision routing (spec):** off-the-shelf **cross-encoder reranker** on the Colab **inference gateway** (`POST /v1/decision/score`)—not LoRA on Ministral. See [docs/05-models-and-runtime.md](./docs/05-models-and-runtime.md).

---

## Prerequisites

- **Python 3.11+**, **[uv](https://docs.astral.sh/uv/)**
- **MongoDB** on `localhost:27017` (`me-mex` dev, `test-me-mex` tests)

---

## Quick start

```bash
cd me-mex
uv sync
./scripts/install-git-hooks.sh   # optional: ruff format/check on every commit
```

`backend/.env` (see `backend/.env.example`):

```env
MONGO_URI=mongodb://localhost:27017
DB_NAME=me-mex
```

```bash
uv run uvicorn main:app --app-dir backend --host 0.0.0.0 --port 8000 --reload
# Optional (non-runtime): bootstrap JSONL for reranker eval — not imported by the API server
cd backend && uv run python -m app.bootstrap.notes_to_jsonl
cd backend && uv run python -m app.bootstrap.split_train_eval data/decision_training/robotics/bootstrap.jsonl --out-dir data/decision_training/robotics
```

Example:

```bash
curl -X POST 'http://localhost:8000/api/projects?name=Demo'
curl -N -X POST http://localhost:8000/api/conversation/turn/stream \
  -H 'Content-Type: application/json' \
  -d '{"text":"hello","thread_id":"t1","context_json":{"active_project_id":"<project_id>"}}'
```

---

## Testing

Requires **MongoDB** on `localhost:27017` and **`backend/.env.test`** (copy from **`backend/.env.test.example`**) with a reachable **`COLAB_INFERENCE_BASE_URL`** (`CHAT_LLM_MODE=live`, `DECISION_SCORER_MODE=live`). Pytest sets `TESTING=1` and loads that file—no conftest override to stub/mock.

From repo root (`me-mex/`):

```bash
# Default gate — honors backend/.env.test (live chat + live decision scorer where used)
uv run pytest

# Extra gateway suites (still uses .env.test)
uv run pytest backend/tests/integration/decision -m scorer -n 0

# Optional: chat/score eval script (see backend/data/decision_training/README.md)
uv run python backend/scripts/eval_decision_model.py --live

# Frontend (dock / voice helpers)
cd frontend && npm install && npm test
```

Manual tunnel smoke (replace with your `trycloudflare` host):

```bash
curl -sS "https://YOUR_HOST.trycloudflare.com/health"
curl -sS -X POST "http://127.0.0.1:8000/api/voice/stt/transcribe" \
  -F "audio=@/path/to/clip.webm"
```

Marker details: [docs/11-testing.md](./docs/11-testing.md), `backend/pytest.ini`.

---

## Layout

```
me-mex/
  docs/                 # product & engineering spec
  backend/
    app/
      agents/           # LangGraph supervisor + workers
      tools/            # deterministic graph tools + search_tools
      db/               # Store / Mongo
      api/              # FastAPI routes
      bootstrap/        # notes → JSONL
      services/         # llm_gateway, decision_scorer, checkpoints, …
    tests/              # unit, integration, e2e
  frontend/             # voice rail + recommendations dock + canvas
  colab/                # vLLM + inference gateway + reranker
```

**Voice STT prerequisites (local):** `uv sync` from repo root (`faster-whisper`; pin **PyAV 12–18** in `pyproject.toml`). Dock uploads **raw WebM** from MediaRecorder; faster-whisper decodes via PyAV. Optional: `WHISPER_MODEL=tiny` if `base.en` misbehaves on your mic.

| Path / API | Meaning |
|------------|---------|
| `backend/app/services/local_stt.py` | **faster-whisper** on Mac CPU for voice rail |
| `backend/app/agents/` | **LangGraph** orchestration inside FastAPI |
| `/api/agent/*` | REST **agent turn** API |
| `/api/voice/stt/transcribe` | Multipart `audio` → `{ text, language }` |

---

## Runtime topology

**Local Mac:** UI, FastAPI (STT + agents), MongoDB. **Colab VM:** vLLM + inference gateway (chat `/v1/*`, reranker `/v1/decision/score`) via one tunnel URL.

```mermaid
flowchart TB
  subgraph local [Local_Mac]
    UI[React_UI]
    API[FastAPI_backend]
    STT[faster_whisper_CPU]
    MG[(MongoDB)]
    UI -->|WebM_STT| API
    API --> STT
    UI -->|turn_stream_SSE| API
    API --> MG
  end
  subgraph colab [Colab_VM]
    CF[cloudflared]
    GW[inference_gateway_7860]
    CF --> GW
    GW --> VLLM[vLLM_GPU]
    GW --> RERANK[BGE_CPU]
  end
  API -->|HTTPS_v1_chat| CF
```

| Env | Example |
|-----|---------|
| `COLAB_INFERENCE_BASE_URL` | `https://YOUR_HOST.trycloudflare.com` (LLM `/v1/…` + `/v1/decision/score` only) |

---

## Local dev stack

1. **MongoDB** — `mongodb://localhost:27017`. Wipe: `./scripts/reset-workspace.sh -y` then restart backend.
2. **Colab** — [colab/RUNBOOK.md](./colab/RUNBOOK.md) tmux stack (vLLM + gateway + tunnel; no speech sidecar).
3. **Backend** — `uv sync` then `./scripts/dev-stack.sh` or `uv run uvicorn main:app --app-dir backend --reload --port 8000`
4. **Frontend** — `cd frontend && npm install && npm run dev` (`VITE_API_BASE_URL=http://127.0.0.1:8000`).

**Voice path:** browser mic → `POST /api/voice/stt/transcribe` (local) → review → `POST /api/conversation/turn/stream` → Colab LLM tokens in dock.

**Voice E2E smoke:**

| Check | Where |
|-------|--------|
| `POST /api/voice/stt/transcribe` 200 with sensible `text` | browser network tab or curl |
| First STT may load Whisper weights | `backend.log` |
| `POST /api/conversation/turn/stream` SSE tokens | `backend.log` |
| `POST /v1/chat/completions` 200 | Colab `gateway.log` / `vllm.log` |

---

## API

All agent and graph endpoints live under **`/api/*`** (`/api/projects`, `/api/conversation/turn/stream`, `/api/agent/resume`, …). Details: [docs/04-agent-orchestration.md](./docs/04-agent-orchestration.md).

**Dock routing:** `POST /api/conversation/turn/stream` runs the conversation-turn **LangGraph** (scope → context → resolve refs → capped Supervisor → materialize `dispatch_tasks`). **Conversation** streams from the Supervisor `conversation` task brief after materialize; specialist jobs enqueue via `dispatch_tasks` (full `work_queue`) without waiting on worker terminal. Job completion triggers a second Supervisor turn → proactive session SSE tokens.

---

## Decision bootstrap and Colab

- **Spec:** [docs/05-models-and-runtime.md](./docs/05-models-and-runtime.md), [reports/2026-11-18-retrieval-methods.md](./reports/2026-11-18-retrieval-methods.md)
- **JSONL:** `app/bootstrap/`, [backend/data/decision_training/README.md](./backend/data/decision_training/README.md)
- **Colab:** [colab/TOPOLOGY.md](./colab/TOPOLOGY.md), [colab/RUNBOOK.md](./colab/RUNBOOK.md), [colab/me_mex_inference_stack.ipynb](./colab/me_mex_inference_stack.ipynb)

```bash
uv run python backend/scripts/eval_decision_model.py --dry-run
# With gateway up: DECISION_SCORER_MODE=live uv run python backend/scripts/eval_decision_model.py --live
```
