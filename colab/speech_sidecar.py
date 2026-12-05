"""
CPU speech HTTP API for Colab (no GPU).

STT uses faster-whisper on CPU (default int8) so weights do not share the L4 with vLLM.
TTS is edge-tts (network API; no local TTS weights on the VM).

  POST /stt/transcribe   multipart field \"audio\" (wav/webm)
  POST /tts/synthesize   JSON { \"text\": \"...\", \"voice\": \"af\" } → audio/wav

Env: WHISPER_MODEL (default base.en), WHISPER_DEVICE=cpu, WHISPER_COMPUTE=int8,
     WHISPER_BEAM_SIZE, WHISPER_LANGUAGE (optional ISO code, e.g. en).

Run: uvicorn speech_sidecar:app --host 127.0.0.1 --port 7861
"""

from __future__ import annotations

import logging
import os
import subprocess
import tempfile
from typing import Literal

_log = logging.getLogger(__name__)

from fastapi import FastAPI, File, UploadFile
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel, Field

STT_MODEL = os.getenv("WHISPER_MODEL", "base.en")
STT_DEVICE = os.getenv("WHISPER_DEVICE", "cpu")
STT_COMPUTE = os.getenv("WHISPER_COMPUTE", "int8")
STT_BEAM_SIZE = max(1, int(os.getenv("WHISPER_BEAM_SIZE", "5")))
STT_LANGUAGE = os.getenv("WHISPER_LANGUAGE") or None
DEFAULT_VOICE = os.getenv("EDGE_TTS_DEFAULT_VOICE", "af_heart")
EDGE_TTS_VOICE = os.getenv("EDGE_TTS_VOICE", "en-US-AriaNeural")

_VOICE_ALIASES: dict[str, str] = {
    "af": "en-US-AriaNeural",
    "af_heart": "en-US-AriaNeural",
    "am": "en-US-GuyNeural",
    "bf": "en-GB-SoniaNeural",
}

app = FastAPI(title="Me-Mex speech sidecar", version="0.1.0")

_whisper_model = None


def _get_whisper():
    global _whisper_model
    if _whisper_model is None:
        from faster_whisper import WhisperModel

        _whisper_model = WhisperModel(STT_MODEL, device=STT_DEVICE, compute_type=STT_COMPUTE)
    return _whisper_model


def _edge_voice_name(voice: str) -> str:
    if voice in _VOICE_ALIASES:
        return _VOICE_ALIASES[voice]
    if "Neural" in voice or voice.startswith(("en-", "es-", "fr-")):
        return voice
    return EDGE_TTS_VOICE


def _mp3_bytes_to_wav(mp3: bytes) -> bytes:
    import subprocess

    proc = subprocess.run(
        [
            "ffmpeg",
            "-hide_banner",
            "-loglevel",
            "error",
            "-i",
            "pipe:0",
            "-f",
            "wav",
            "pipe:1",
        ],
        input=mp3,
        capture_output=True,
        check=False,
    )
    if proc.returncode != 0:
        err = (proc.stderr or b"").decode("utf-8", errors="replace").strip()
        raise RuntimeError("ffmpeg mp3→wav failed (apt install ffmpeg on Colab): " + err)
    return proc.stdout


async def _synthesize_tts(text: str, voice: str, speed: float) -> bytes:
    import edge_tts

    edge_voice = _edge_voice_name(voice)
    rate_pct = round((speed - 1.0) * 100)
    rate = f"{rate_pct:+d}%"
    communicate = edge_tts.Communicate(text, edge_voice, rate=rate)
    mp3 = bytearray()
    async for chunk in communicate.stream():
        if chunk["type"] == "audio":
            mp3.extend(chunk["data"])
    if not mp3:
        raise RuntimeError("edge-tts produced no audio")
    return _mp3_bytes_to_wav(bytes(mp3))


def _prepare_whisper_input(data: bytes, suffix: str) -> tuple[str, list[str]]:
    """Write upload to disk; normalize WebM to 16 kHz mono WAV when possible."""
    if not suffix.startswith("."):
        suffix = f".{suffix}"
    cleanup: list[str] = []
    with tempfile.NamedTemporaryFile(suffix=suffix, delete=False) as tmp:
        tmp.write(data)
        in_path = tmp.name
    cleanup.append(in_path)

    if suffix != ".webm":
        return in_path, cleanup

    out_path = f"{in_path}.16k.wav"
    proc = subprocess.run(
        [
            "ffmpeg",
            "-hide_banner",
            "-loglevel",
            "error",
            "-y",
            "-i",
            in_path,
            "-ac",
            "1",
            "-ar",
            "16000",
            out_path,
        ],
        capture_output=True,
        check=False,
    )
    if proc.returncode == 0 and os.path.isfile(out_path) and os.path.getsize(out_path) > 44:
        cleanup.append(out_path)
        return out_path, cleanup
    if os.path.isfile(out_path):
        os.unlink(out_path)
    return in_path, cleanup


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok", "stt": STT_MODEL, "tts": "edge"}


@app.post("/stt/transcribe")
async def transcribe(audio: UploadFile = File(...)) -> JSONResponse:  # noqa: B008
    data = await audio.read()
    suffix = ".wav"
    if audio.filename and "." in audio.filename:
        suffix = "." + audio.filename.rsplit(".", 1)[-1].lower()
    path, cleanup_paths = _prepare_whisper_input(data, suffix)
    language = None
    text = ""
    whisper_input = os.path.basename(path)
    try:
        model = _get_whisper()
        segments, info = model.transcribe(
            path,
            beam_size=STT_BEAM_SIZE,
            language=STT_LANGUAGE,
        )
        language = getattr(info, "language", None)
        text = " ".join(s.text.strip() for s in segments).strip()
    finally:
        for p in cleanup_paths:
            try:
                os.unlink(p)
            except OSError:
                pass
    if not text and len(data) > 1000:
        _log.warning(
            "STT empty transcript (%d bytes, suffix=%s, whisper_input=%s)",
            len(data),
            suffix,
            whisper_input,
        )
    return JSONResponse({"text": text, "language": language})


class TTSRequest(BaseModel):
    text: str = Field(min_length=1, max_length=8000)
    voice: str = DEFAULT_VOICE
    speed: float = 1.0
    format: Literal["wav"] = "wav"


@app.post("/tts/synthesize")
async def synthesize(body: TTSRequest) -> Response:
    try:
        wav = await _synthesize_tts(body.text, body.voice, body.speed)
    except RuntimeError as exc:
        return JSONResponse(status_code=503, content={"detail": str(exc)})
    return Response(content=wav, media_type="audio/wav")
