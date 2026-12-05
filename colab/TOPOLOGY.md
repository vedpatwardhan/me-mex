# Colab inference topology (Me-Mex)

Me-Mex **Colab** hosts **vLLM (Ministral)** and the **inference gateway** (chat proxy + **BGE reranker** on CPU). **Voice STT** runs on your **local Mac backend** (`faster-whisper` via `POST /api/voice/stt/transcribe`). **TTS** is not used.

## Single public URL

```
cloudflared tunnel
       │
       ▼
inference_gateway :7860  (public)
       │
       ├── POST /v1/chat/completions  →  vLLM :8000 (GPU)
       └── POST /v1/decision/score      →  reranker (CPU, in gateway process)
```

**Why one port?** `COLAB_INFERENCE_BASE_URL` on the Mac points at this tunnel host. The backend calls `{base}/v1/...` for chat and `{base}/v1/decision/score` for routing ([`HttpDecisionScorer`](../backend/app/services/decision_scorer.py)).

## Voice (local, not Colab)

```
Browser CaptureRail
  → POST http://127.0.0.1:8000/api/voice/stt/transcribe  (local faster-whisper)
  → review → POST /api/conversation/turn/stream
  → LLM tokens via Colab /v1
```

## Files on the Colab VM

| File | Role |
|------|------|
| [inference_gateway.py](./inference_gateway.py) | Public entry: `/v1/*`, `/v1/decision/score` |
| [reranker_service.py](./reranker_service.py) | Cross-encoder loaded in gateway |
| [start_inference_tmux.sh](./start_inference_tmux.sh) | vLLM + gateway + tunnel |
| [requirements-colab.txt](./requirements-colab.txt) | vLLM + gateway deps |

See [RUNBOOK.md](./RUNBOOK.md) for bring-up.
