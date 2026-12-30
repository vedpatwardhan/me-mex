# Colab inference — operator runbook

Bring up **remote inference** for Me-Mex v2 on a Colab GPU VM: **Ministral chat (vLLM)** and **BGE cross-encoder decision routing** behind **one HTTPS URL**. **Voice STT is local** on your Mac backend — not on Colab.

**See also:** [TOPOLOGY.md](./TOPOLOGY.md) · [me_mex_inference_stack.ipynb](./me_mex_inference_stack.ipynb) · [docs/05-models-and-runtime.md](../docs/05-models-and-runtime.md)

---

## 1. What runs where

| Capability | Colab process | Path (via tunnel) | Local env |
|------------|---------------|-------------------|-----------|
| **Chat / tools** | vLLM `:8000` (GPU) | `POST …/v1/chat/completions` | `COLAB_INFERENCE_BASE_URL`, `CHAT_LLM_MODE=live` |
| **Decision routing** | Gateway CPU (cross-encoder) | `POST …/v1/decision/score` | `DECISION_SCORER_MODE=live` |
| **Voice STT** | *not on Colab* | `POST http://127.0.0.1:8000/api/voice/stt/transcribe` | local `faster-whisper` + ffmpeg |

**Public entrypoint:** `inference_gateway` on **`:7860`**. Point cloudflared here — not at vLLM `:8000`.

**Reranker:** `BGE_RERANKER_MODEL` (default `BAAI/bge-reranker-base`) loads in the gateway process on **`BGE_RERANKER_DEVICE`** (default **`cpu`** — keep it off the vLLM GPU). First `/health` or `/v1/decision/score` may download weights from Hugging Face.

---

## 2. Prerequisites

**Colab:** GPU runtime (T4/L4); Hugging Face login for Ministral (notebook §2); `colab/` files on the VM (`inference_gateway.py`, `reranker_service.py`, `scoring_text.py`, `requirements-colab.txt`).

**Mac:** `uv sync`; `backend/.env` from [`.env.example`](../backend/.env.example). Mongo only if you run full pytest/e2e — not required for gateway smoke alone.

### 2.1 Pip install (Colab)

From `colab/` on the VM:

```bash
cd /content/me-mex/colab   # or your clone path

# Core: vLLM + gateway reranker
pip install -q -r requirements-colab.txt
pip uninstall -y torchaudio 2>/dev/null || true

```

**Mac backend (voice STT):** `brew install ffmpeg`, `uv sync`, then `POST /api/voice/stt/transcribe` on port 8000.

---

## 3. Colab bring-up — processes, not “two commands”

On Colab you need **several long-running processes** on the same VM. They are **not** one notebook cell that blocks forever, and the public URL must **not** point at vLLM directly.

### 3.1 What actually runs (Phase 1 minimum = 3 processes)

| # | Process | Port | Role |
|---|---------|------|------|
| **1** | **vLLM** | `8000` (localhost) | Ministral **chat** on GPU |
| **2** | **inference_gateway** | `7860` | Proxies `/v1/chat/*` → vLLM; serves `/v1/decision/score` (**BGE reranker** loads inside this process on CPU) |
| **3** | **cloudflared** | HTTPS | Tunnel from internet → **`7860` only** |

```text
Internet ──cloudflared──► gateway :7860 ──┬── proxy ──► vLLM :8000 (GPU)
                                         └── BGE reranker (in-process CPU)
```

**Blocking rule:** `vllm serve` and `uvicorn` **block the shell** in the foreground. Use **tmux windows**, **notebook background** (`&` / `Popen`), or **`tee` to log files** — Colab gives you **one** embedded terminal, not multiple tabs.

### 3.2 Canonical commands (copy-paste)

Run from **`colab/`** on the Colab VM after §2 deps + HF login. **Order:** (1) vLLM → wait for `/v1/models` → (2) gateway → (3) cloudflared. Voice STT runs on the **Mac backend**, not Colab.

Append `2>&1 | tee -a logs/<name>.log` (see §3.3). Or use **§3.4** tmux/script to run the same commands.

#### (1) vLLM — chat on GPU (`:8000`)

Colab notebook cell (blocks unless you use tmux or suffix `&` + log redirect):

```bash
vllm serve mistralai/Ministral-3-8B-Reasoning-2512 \
    --host 127.0.0.1 \
    --port 8000 \
    --tokenizer-mode mistral \
    --config-format mistral \
    --load-format mistral \
    --enable-auto-tool-choice \
    --tool-call-parser mistral \
    --reasoning-parser mistral \
    --max-model-len 12288 \
    --max-num-seqs 4 \
    --max-num-batched-tokens 8192 \
    --gpu-memory-utilization 0.90 \
    --enable-prefix-caching
```

In a **notebook** code cell, prefix with `!` on the first line only, or paste into a **tmux** `scorer` window.

Ready check (another cell or shell):

```bash
curl -s http://127.0.0.1:8000/v1/models
```

Set Mac/backend `LLM_MODEL_NAME=mistralai/Ministral-3-8B-Reasoning-2512` to match.

#### (2) Inference gateway — public HTTP surface + reranker (`:7860`)

Start **after** vLLM is healthy. Proxies chat to `:8000`; serves `/v1/decision/score` on CPU.

```bash
cd /content/me-mex/colab
export VLLM_BASE=http://127.0.0.1:8000/v1
export BGE_RERANKER_MODEL=BAAI/bge-reranker-base
export BGE_RERANKER_DEVICE=cpu
export LLM_MODEL_NAME=mistralai/Ministral-3-8B-Reasoning-2512
uvicorn inference_gateway:app --host 0.0.0.0 --port 7860
```

Ready check:

```bash
curl -s http://127.0.0.1:7860/health
```

#### (3) cloudflared — tunnel to **gateway**, not vLLM

v1 tunneled **`127.0.0.1:8000`** (vLLM only). v2 tunnels **`127.0.0.1:7860`** (gateway) so chat and `/v1/decision/score` share one hostname. Voice STT is on the **Mac backend**, not Colab.

```bash
cd /content/me-mex/colab
curl -L https://github.com/cloudflare/cloudflared/releases/latest/download/cloudflared-linux-amd64 -o cloudflared
chmod +x cloudflared
./cloudflared tunnel --url http://127.0.0.1:7860 --http-host-header "127.0.0.1:7860"
```

Copy the printed `https://….trycloudflare.com` URL → Mac:

`COLAB_INFERENCE_BASE_URL=https://….trycloudflare.com`

Optional: [notebook §8](me_mex_inference_stack.ipynb) installs the binary under `/usr/local/bin/cloudflared`; either path is fine.

### 3.3 Log files (all bring-up paths)

Every long-running process should append to **`colab/logs/`** on the Colab VM (not committed to git). Use **`tee -a`** so you still see output in tmux or notebook while persisting for later debugging.

| Log file | Process | Typical contents |
|----------|---------|------------------|
| `logs/vllm.log` | vLLM `:8000` | Model load, OOM, request errors |
| `logs/gateway.log` | `inference_gateway` `:7860` | Uvicorn access log, reranker load, proxy errors to vLLM |
| `logs/cloudflared.log` | cloudflared | **Public HTTPS URL** (`trycloudflare.com`), tunnel errors |

Create the directory once per session:

```bash
cd /content/me-mex/colab   # your COLAB_DIR
mkdir -p logs
```

**Pattern** (use in tmux or notebook `!` cells):

```bash
some_long_running_command 2>&1 | tee -a logs/<name>.log
```

**Follow logs** from a notebook cell or the tmux `logs` window. Create empty placeholders first so `tail -F` does not error while gateway/tunnel have not started yet (`gateway.log` / `cloudflared.log` appear only after their `sleep` windows):

```bash
touch logs/vllm.log logs/gateway.log logs/cloudflared.log
tail -F logs/vllm.log logs/gateway.log logs/cloudflared.log
```

Download for offline debugging: Colab **Files** pane → `colab/logs/` → right-click → download. When reporting issues, attach the relevant `.log` snippets (startup through first error).

### 3.4 Recommended: **tmux** (one Colab terminal, four windows)

Colab does **not** provide multiple terminal tabs. Use **tmux** so each process has its own window and **tee** writes `logs/*.log`.

Session name: **`me-mex-inference`**

| Window | Starts | Log file |
|--------|--------|----------|
| `scorer` | vLLM on `:8000` | `logs/vllm.log` |
| `gateway` | after ~90s, gateway `:7860` | `logs/gateway.log` |
| `tunnel` | after ~120s, cloudflared → `:7860` | `logs/cloudflared.log` |
| `logs` | `tail -F` on all three logs | — |

#### 3.4a Fast path — helper script

```bash
apt-get update -qq && apt-get install -y -qq tmux
unset TMUX
cd /content/me-mex/colab
chmod +x start_inference_tmux.sh
./start_inference_tmux.sh reasoning 8b
tmux attach -t me-mex-inference
```

Same as [start_inference_tmux.sh](./start_inference_tmux.sh) (optional `./start_inference_tmux.sh instruct` for Instruct weights).

#### 3.4b Spin up tmux — full command block (no script)

Paste into **one** Colab terminal or a notebook `%%bash` cell. Set `COLAB_DIR` if your repo is not under `/content/me-mex/colab`.

```bash
set -e
COLAB_DIR=/content/me-mex/colab
SESSION=me-mex-inference

apt-get update -qq && apt-get install -y -qq tmux
cd "$COLAB_DIR"
mkdir -p logs
touch logs/vllm.log logs/gateway.log logs/cloudflared.log
tmux kill-session -t "$SESSION" 2>/dev/null || true

# Window: vllm
tmux new-session -d -s "$SESSION" -n vllm
tmux send-keys -t "${SESSION}:vllm" \
  "cd ${COLAB_DIR} && vllm serve mistralai/Ministral-3-8B-Reasoning-2512 \
    --host 127.0.0.1 --port 8000 \
    --tokenizer-mode mistral --config-format mistral --load-format mistral \
    --enable-auto-tool-choice --tool-call-parser mistral --reasoning-parser mistral \
    --max-model-len 12288 --max-num-seqs 4 --max-num-batched-tokens 8192 \
    --gpu-memory-utilization 0.90 --enable-prefix-caching \
    2>&1 | tee -a logs/vllm.log" C-m

# Window: gateway (waits for vLLM load)
tmux new-window -t "$SESSION" -n gateway
tmux send-keys -t "${SESSION}:gateway" \
  "sleep 90 && cd ${COLAB_DIR} && \
    export VLLM_BASE=http://127.0.0.1:8000/v1 \
    BGE_RERANKER_MODEL=BAAI/bge-reranker-base \
    BGE_RERANKER_DEVICE=cpu \
    LLM_MODEL_NAME=mistralai/Ministral-3-8B-Reasoning-2512 && \
    uvicorn inference_gateway:app --host 0.0.0.0 --port 7860 \
    2>&1 | tee -a logs/gateway.log" C-m

# Window: tunnel (waits for gateway)
tmux new-window -t "$SESSION" -n tunnel
tmux send-keys -t "${SESSION}:tunnel" \
  "sleep 120 && cd ${COLAB_DIR} && \
    (test -x ./cloudflared || (curl -L https://github.com/cloudflare/cloudflared/releases/latest/download/cloudflared-linux-amd64 -o cloudflared && chmod +x cloudflared)) && \
    ./cloudflared tunnel --url http://127.0.0.1:7860 --http-host-header \"127.0.0.1:7860\" \
    2>&1 | tee -a logs/cloudflared.log" C-m

# Window: tail logs
tmux new-window -t "$SESSION" -n logs
tmux send-keys -t "${SESSION}:logs" \
  "cd ${COLAB_DIR} && tail -F logs/vllm.log logs/gateway.log logs/cloudflared.log" C-m

tmux attach -t "$SESSION"
```

After detach (`Ctrl-b` then `d`), re-attach anytime:

```bash
tmux attach -t me-mex-inference
```

Copy the tunnel URL from the **`tunnel`** window or `logs/cloudflared.log` → Mac `COLAB_INFERENCE_BASE_URL=…` (§4).

#### 3.4c Spin up tmux — interactive (four windows by hand)

Use this if you want to start **gateway** only after `curl -s http://127.0.0.1:8000/v1/models` succeeds (skip fixed `sleep`).

```bash
apt-get update -qq && apt-get install -y -qq tmux
cd /content/me-mex/colab && mkdir -p logs
touch logs/vllm.log logs/gateway.log logs/cloudflared.log
tmux new -s me-mex-inference
```

Inside tmux:

1. **Window 0** — paste **§3.2 (1) vLLM** and append: `2>&1 | tee -a logs/vllm.log`. Wait until models load (or run `curl` from another Colab cell).
2. `Ctrl-b` `c` → rename `gateway`. Run **§3.2 (2)** + `2>&1 | tee -a logs/gateway.log`.
3. `Ctrl-b` `c` → rename `tunnel`. Run **§3.2 (3)** + `2>&1 | tee -a logs/cloudflared.log`.
4. `Ctrl-b` `c` → rename `logs`. Run §3.3 `touch` + `tail -F`.

#### 3.4d tmux controls (Colab terminal)

| Keys | Action |
|------|--------|
| `Ctrl-b` `d` | Detach (servers keep running) |
| `tmux attach -t me-mex-inference` | Re-attach |
| `Ctrl-b` `w` | Pick window by name |
| `Ctrl-b` `n` / `p` | Next / previous window |
| `Ctrl-b` `|` | Split pane (optional) |
| `tmux kill-session -t me-mex-inference` | Stop all windows in session |

### 3.5 Alternative: notebook cells (background + logs)

Open **[me_mex_inference_stack.ipynb](./me_mex_inference_stack.ipynb)**. Prefer adding **`tee -a logs/…`** to each background start (the stock notebook uses `Popen` / `&` without files — fine for smoke, weak for debugging).

| Order | Section | What happens |
|-------|---------|----------------|
| §0–§2 | Setup | `mkdir -p logs`, deps, HF login |
| §5 | vLLM | `vllm … &` + wait loop → also redirect: `… 2>&1 \| tee -a logs/vllm.log &` |
| §6 | Gateway | after vLLM ready → `logs/gateway.log` |
| §7 | Tunnel | cloudflared → `logs/cloudflared.log` (URL appears here) |
| §8 | Smoke | Public HTTP checks |

For day-to-day ops with readable history, **§3.4 tmux** is usually easier than editing notebook `Popen` calls.

### 3.6 What not to do

- Point cloudflared at vLLM **`:8000`** instead of gateway **`:7860`**.
- Run `vllm serve` in a **blocking** notebook cell with no `&` and no tmux window.
- Start **gateway** before vLLM responds on `/v1/models`.
- Rely on notebook output alone with no **`logs/`** files when something fails mid-session.

Paste the tunnel hostname into local config (§4).

---

## 4. Local `.env`

```env
COLAB_INFERENCE_BASE_URL=https://YOUR_SUBDOMAIN.trycloudflare.com
CHAT_LLM_MODE=live
DECISION_SCORER_MODE=live
LLM_MODEL_NAME=mistralai/Ministral-3-8B-Reasoning-2512
LLM_TIMEOUT=180
```

Set **only the tunnel origin** (no `/v1`). The backend appends paths:

- `{base}/v1/chat/completions`, `{base}/v1/decision/score`

Voice STT: local Mac `POST /api/voice/stt/transcribe` (not Colab).

`LLM_MODEL_NAME` must match the weights vLLM is serving.

---

## 5. Verification

### Health

```bash
curl -sS "https://YOUR_SUBDOMAIN.trycloudflare.com/health"
```

Expect `status`, `scorer`, `reranker_model`.

### Decision `/v1/decision/score`

```bash
curl -sS -X POST "https://YOUR_SUBDOMAIN.trycloudflare.com/v1/decision/score" \
  -H "Content-Type: application/json" \
  -d '{
    "query_node": {"id": "q", "title": "query", "node_kind": "ROOT"},
    "frontier": [
      {"id": "a", "title": "A", "node_kind": "CONCEPT_M"},
      {"id": "b", "title": "B", "node_kind": "CONCEPT_M"}
    ]
  }'
```

Expect `relevance_probs` with keys `a` and `b`, probabilities summing ≈ 1.

### Voice STT (Mac backend)

Colab does **not** host STT/TTS. On the Mac: `uv sync`, dev stack up, then `POST http://127.0.0.1:8000/api/voice/stt/transcribe` with multipart `audio` (WebM from the UI). See [README.md](../README.md) smoke table.

### Backend (Mac)

```bash
cd me-mex/backend
DECISION_SCORER_MODE=live uv run pytest tests/integration/decision -m scorer -v
```

Marker `scorer` = live **inference gateway** (chat proxy + reranker). Phase 1 ops gate per [docs/11-testing.md](../docs/11-testing.md).

### Chat (optional)

`CHAT_LLM_MODE=live` and `POST /api/conversation/turn/stream`, or call `llm_gateway` directly.

---

## 6. Optional — reranker quality eval (local)

**Not part of Colab bring-up.** After the tunnel works, you can score held-out bootstrap rows on your Mac:

```bash
cd me-mex/backend
# Generate val.jsonl if needed — see backend/data/decision_training/README.md
DECISION_SCORER_MODE=live uv run python scripts/eval_decision_model.py \
  --val data/decision_training/robotics/val.jsonl --live \
  --out data/decision_training/eval_report.json
```

Optional thresholds: `data/decision_training/eval_gate.json`.

---

## 7. Phase 1 ops checklist

- [ ] vLLM healthy on Colab `8000`
- [ ] Gateway `/health` shows reranker model
- [ ] Tunnel URL in `COLAB_INFERENCE_BASE_URL` (no `/v1` suffix)
- [ ] `pytest -m scorer` (decision integration) green
- [ ] (Optional) `eval_decision_model.py --live` + saved report
- [ ] (Optional) full `uv run pytest` with Mongo

---

## 8. Troubleshooting

| Symptom | Fix |
|---------|-----|
| 404 on `/v1/decision/score` | Tunnel must target gateway **`:7860`**, not vLLM `:8000` |
| Decision fails, chat works | Set `COLAB_INFERENCE_BASE_URL` to gateway host (backend adds `/v1`) |
| vLLM OOM | Confirm `BGE_RERANKER_DEVICE=cpu` and `/health` shows `reranker_device: cpu`; lower `--max-num-seqs` (e.g. 2), `--gpu-memory-utilization`, or `--max-model-len`; 3b profile or FP8 weights |
| Slow first decision | BGE download; warm with `/health` |
| Uniform probs + `warning` in JSON | Read `logs/gateway.log`; HF access; Colab CPU RAM |
| Empty notebook output but failures on Mac | Inspect `colab/logs/*.log` on the VM |
| Tunnel broke | New Colab session → new URL → update `.env` |

---

## 9. Files in `colab/`

| File | Purpose |
|------|---------|
| [me_mex_inference_stack.ipynb](./me_mex_inference_stack.ipynb) | Operator notebook |
| [inference_gateway.py](./inference_gateway.py) | vLLM proxy + `/v1/decision/score` |
| [reranker_service.py](./reranker_service.py) | Cross-encoder scoring |
| [scoring_text.py](./scoring_text.py) | Pair text formatting |
| [requirements-colab.txt](./requirements-colab.txt) | Core pip pins (vLLM, gateway) |
| [TOPOLOGY.md](./TOPOLOGY.md) | Architecture diagram |
| [start_inference_tmux.sh](./start_inference_tmux.sh) | tmux session + `logs/*.log` via `tee` |
| `logs/` | Runtime log directory on Colab (gitignored `*.log`) |

---

## 10. Voice rail (Mac + Colab LLM)

| Step | Where |
|------|--------|
| STT | Mac backend `faster-whisper` — `POST /api/voice/stt/transcribe` |
| Chat / reranker | Colab gateway — `COLAB_INFERENCE_BASE_URL` (no `/stt` or `/tts`) |
| UI | `CaptureRail` → review transcript → `POST /api/conversation/turn/stream` |

See [2811_changelog.md](../docs/2811_changelog.md) and [12-demo-runbook.md](../docs/12-demo-runbook.md).
