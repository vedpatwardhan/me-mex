# 2811 changelog — voice-in / text-out (2026-11-28)

## Summary

Product voice is **browser mic → local backend STT (`faster-whisper`) → transcript review → `POST /api/conversation/turn/stream` SSE → dock turn thread**. **LiveKit**, **`voice_worker/`**, **Colab STT/TTS**, and **agent TTS** are removed. **Colab** is **vLLM chat + decision reranker only**. **Auto-commit:** gist, scope, link, and intra-doc writes land on worker success; **revert turn** is undo. **HITL:** only **reorg** uses dock confirm + `POST /api/agent/resume`.

## Superseded (do not follow for new work)

| Doc | Section / claim | Replacement |
|-----|-----------------|-------------|
| `04-agent-orchestration.md` | LiveKit STT→TTS topology | This changelog + HTTP voice flow below |
| `06-workflows.md` | LiveKit room / mute tied to SFU worker | Voice rail (`CaptureRail.tsx` + `dockTurnClient.ts`) |
| `11-testing.md` | `-m livekit`, voice worker smokes | Default `uv run pytest`; `dock_turn_plane` HTTP/SSE tests |
| `README.md` | LiveKit SFU + `voice_worker` mandatory | `./scripts/dev-stack.sh` → backend + frontend + Mongo only |
| `colab/*` speech sidecar / `/stt` `/tts` | Colab speech stack | [colab/TOPOLOGY.md](../colab/TOPOLOGY.md) vLLM-only |

## Still valid

- `POST /api/conversation/turn/stream`, Supervisor dispatch, **Colab LLM**
- `POST /api/voice/stt/transcribe` on **local backend** (not Colab)
- Dock turn thread (`dockStreamReducer`, `useDockState`)
- `GET /api/agent/session/events` SSE (proactive / job updates)
- Reorg confirm via `POST /api/agent/resume` (other approval types return 410)

## New canonical flow

```
Browser mic (MediaRecorder WebM on mute)
  → POST http://127.0.0.1:8000/api/voice/stt/transcribe (local faster-whisper)
  → Review UI (CaptureRail)
  → POST /api/conversation/turn/stream (SSE tokens / turn_end)
  → Dock right pane (Colab vLLM for dialogue)
Proactive: GET /api/agent/session/events → job_update / assistant_followup
Cancel turn: AbortController on stream + POST /api/conversation/turn/abort
```

## Testing notes

- **Removed:** `pytest.mark.livekit`, `voice_worker/tests/`, Colab speech sidecar from product path
- **Kept:** `dock_turn_plane`, `test_dock_conversation_stream.py`, `dockStreamReducer.test.ts`, `test_stt_transcribe_route.py`

## Follow-up (2025-12)

- **Dock STT (canonical):** [`utteranceRecorder.ts`](../frontend/src/services/utteranceRecorder.ts) → raw **WebM** → [`local_stt.py`](../backend/app/services/local_stt.py) (`faster-whisper`, `transcribe(path, beam_size=1)` defaults). No client WAV re-encode, no server ffmpeg subprocess, no Colab STT.
- Session starts **muted**; unmute while Listening → speak → mute → review → send.
- Troubleshooting empty STT: set `WHISPER_MODEL=tiny` in backend env; see [README.md](../README.md).
- Optional later pass: fold this changelog into `04-agent-orchestration.md` (deferred).
