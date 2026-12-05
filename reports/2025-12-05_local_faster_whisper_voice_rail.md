# Local faster-whisper voice rail & Colab speech removal

**Date:** 2025-12-05 (Saturday)  
**Project:** Me-Mex (`me-mex`)  
**Scope:** Capture rail STT, backend inference split, Colab operator docs

> **Superseded (same day):** Sections 4–5 below describe an intermediate dock path (client WAV / server ffmpeg / kwargs tuning) that was **removed**. **Current product:** raw WebM upload → [`local_stt.py`](../backend/app/services/local_stt.py) `transcribe(path, beam_size=1)` only. See [`docs/2811_changelog.md`](../docs/2811_changelog.md) follow-up (2025-12).

---

## 1. Executive summary

Voice capture on the dock (`CaptureRail`) now transcribes utterances on the **local FastAPI backend** using **faster-whisper** (CPU `base.en`, int8), not Colab HTTP STT. The browser still records **WebM** via `MediaRecorder` on mute; the backend converts with **ffmpeg** when needed, transcribes in a **thread pool** so the event loop stays responsive, and returns plain text for review before `POST /api/conversation/turn/stream`.

**Colab** is explicitly **vLLM chat + BGE decision reranker only**. The Colab `speech_sidecar`, gateway `/stt` and `/tts` proxies, and backend `ColabSpeechClient` are removed so docs and code cannot imply tunnel speech.

Colab LLM/reranker behavior is unchanged; only the STT path moved local.

---

## 2. Problem and decision

Earlier iterations sent browser WebM to Colab STT and often got HTTP 200 with empty or junk transcripts. Colab upload debugging, client WAV re-encode, and browser Xenova on the rail were rejected. **Local faster-whisper** on the dev Mac (M2, 16 GB RAM) matches pre–LiveKit browser-Whisper ergonomics with a single server-side model and consistent ffmpeg handling.

**Non-goals in this change:** Colab STT/TTS proxy restoration, LiveKit `voice_worker`, agent TTS, transcript regex/heuristics on STT output.

---

## 3. Target flow

```text
User → CaptureRail (unmute / speak / mute)
     → UtteranceRecorder.stop() → WebM blob
     → POST /api/voice/stt/transcribe (multipart audio) @ 127.0.0.1:8000
     → local_stt: ffmpeg → 16 kHz WAV → faster-whisper (asyncio.to_thread)
     → Review transcript in UI
     → POST /api/conversation/turn/stream (SSE; Colab vLLM)
```

---

## 4. Backend

| Change | Detail |
|--------|--------|
| **Added** `backend/app/services/local_stt.py` | Ported `_prepare_whisper_input` + transcribe from deleted `speech_sidecar.py`; lazy `WhisperModel`; env `WHISPER_MODEL`, `WHISPER_DEVICE`, `WHISPER_COMPUTE`, `WHISPER_BEAM_SIZE`, `WHISPER_LANGUAGE`. |
| **Updated** `backend/app/api/routes.py` | `voice_stt_transcribe` calls `local_stt.transcribe_upload` only; 400 empty audio; 503 missing deps/ffmpeg. |
| **Deleted** `backend/app/services/speech_client.py` | Colab speech HTTP client. |
| **Deleted** `backend/tests/unit/services/test_speech_client.py` | Obsolete unit tests. |
| **Added** `backend/tests/unit/test_voice_stt_route.py` | FastAPI route tests with mocked `local_stt`. |
| **Updated** `backend/app/config.py`, `backend/.env.example` | Comments: `COLAB_INFERENCE_BASE_URL` = LLM + reranker; STT local. |
| **Updated** `pyproject.toml`, `uv.lock` | `faster-whisper>=1.0.0`, `av>=12.0.0`. |

**Operator setup:** `brew install ffmpeg`, `uv sync` from repo root. First STT request may download Whisper weights.

---

## 5. Frontend

| Change | Detail |
|--------|--------|
| **Updated** `frontend/src/services/dockTurnClient.ts` | `transcribeAudio(webmBlob)` → `POST ${VITE_API_BASE_URL}/api/voice/stt/transcribe`; returns `{ text, sttSource: 'local' }`; Colab upload/diagnostics removed. |
| **Updated** `frontend/src/components/CaptureRail.tsx` | STT errors: 503 → model/ffmpeg unavailable; empty text → no speech detected; network → cannot reach backend. |
| **Added** `frontend/src/services/utteranceRecorder.ts` | Mute/unmute WebM capture (session starts muted). |
| **Added** `frontend/src/utils/micConstraints.ts` | Shared mic constraint helpers. |
| **Updated** `frontend/src/utils/sttAudio.ts` | Removed unused dock `analyzeWebmUtterance` / `webmUtteranceToWav` helpers. |
| **Updated** `frontend/src/services/voiceService.ts` | Left-rail / Xenova path retained; not used by Capture rail STT. |
| **Added** `frontend/tests/dockTurnClient.test.ts` | Mock `fetch` for local STT upload URL and body. |
| **Added** `frontend/tests/utteranceRecorder.test.ts` | Recorder contract tests. |
| **Updated** `frontend/tests/sttAudio.test.ts` | Align with pruned utils. |

---

## 6. Colab stack (removed speech)

| Removed / changed | Detail |
|-------------------|--------|
| **Deleted** `colab/speech_sidecar.py` | Whisper + edge-tts sidecar. |
| **Deleted** `colab/requirements-colab-speech.txt` | Speech-only pip pins. |
| **Updated** `colab/inference_gateway.py` | No `SPEECH_BASE`, `/stt/*`, `/tts/*`; health = vLLM + reranker. |
| **Updated** `colab/start_inference_tmux.sh` | No speech tmux window / `speech.log`. |
| **Updated** `colab/requirements-colab.txt` | Dropped speech requirements reference. |
| **Rewritten** `colab/TOPOLOGY.md`, `colab/RUNBOOK.md` | vLLM + gateway + tunnel only; Mac STT section in verification. |
| **Updated** `colab/me_mex_inference_stack.ipynb` | Two-service table; removed speech cells; gateway env without `SPEECH_BASE`; §10 = Mac STT + Colab LLM. |

**Unchanged:** `colab/reranker_service.py`, vLLM proxy paths, `/v1/decision/score`.

---

## 7. Documentation

| File | Update |
|------|--------|
| `docs/2811_changelog.md` | Canonical local STT flow; Colab speech superseded. |
| `README.md` | Topology, ffmpeg + `uv sync`, smoke table (localhost STT). |
| `docs/02-user-experience.md` | Voice tables without Colab Whisper / edge-tts on rail. |
| `docs/04-agent-orchestration.md` | Transport canon header; legacy LiveKit marked. |
| `docs/05-models-and-runtime.md` | STT = local faster-whisper; Colab = Ministral + reranker. |
| `docs/06-workflows.md`, `docs/12-demo-runbook.md` | STT troubleshooting = local backend. |
| `docs/10-open-questions.md` | M1 row: no Colab STT/TTS on gateway. |
| `docs/11-testing.md` | `test_voice_stt_route.py`, `dockTurnClient.test.ts` rows. |

**Note:** Older phasing text in `docs/09-phasing.md` may still mention legacy LiveKit/Colab speech; product path and Colab ops docs match this report.

---

## 8. Testing performed

| Suite | Result |
|-------|--------|
| `uv run pytest backend/tests/unit/test_voice_stt_route.py -n0` | 2 passed (mocked `local_stt`) |
| `cd frontend && npm test -- --run` | 35 passed (includes `dockTurnClient.test.ts`) |

**Not run in CI for this report:** live faster-whisper on real WebM (manual smoke below).

---

## 9. Manual smoke checklist

1. Colab tunnel URL set for **LLM/reranker only** (`COLAB_INFERENCE_BASE_URL`, no `/v1` suffix).
2. `brew install ffmpeg`; `cd me-mex && uv sync`; `./scripts/dev-stack.sh`.
3. Hard refresh UI → start session → **unmute** → speak → **mute**.
4. DevTools Network: `POST http://127.0.0.1:8000/api/voice/stt/transcribe` (not Colab host).
5. Review shows sensible transcript; **Send** → dock SSE streams (Colab LLM).
6. Optional: ~60 s clip — transcribing may take tens of seconds; other API calls should remain responsive.

---

## 10. File inventory (git)

**Added:** `backend/app/services/local_stt.py`, `backend/tests/unit/test_voice_stt_route.py`, `frontend/src/services/utteranceRecorder.ts`, `frontend/src/utils/micConstraints.ts`, `frontend/tests/dockTurnClient.test.ts`, `frontend/tests/utteranceRecorder.test.ts`, this report.

**Deleted:** `backend/app/services/speech_client.py`, `backend/tests/unit/services/test_speech_client.py`, `colab/speech_sidecar.py`, `colab/requirements-colab-speech.txt`.

**Modified:** README, backend routes/config/env examples, colab gateway/tmux/notebook/RUNBOOK/TOPOLOGY, docs listed in §7, frontend CaptureRail/dockTurnClient/sttAudio/voiceService, `pyproject.toml`, `uv.lock`, `backend/.env.test` (Colab tunnel URL for integration tests).

**Excluded from commit:** stray `Screenshot 2026-11-24…png` in repo root (not part of this feature).

---

## 11. Follow-ups (optional)

- Client-side PCM→WAV (`buildSttWavFromPcm`) only if local ffmpeg path still yields empty text on specific browsers.
- Optional skipped live STT pytest behind a marker.
- Sweep `docs/09-phasing.md` and related legacy LiveKit wording for consistency.
