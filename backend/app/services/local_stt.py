"""Local faster-whisper STT for voice rail — raw WebM upload, reference-style decode."""

from __future__ import annotations

import asyncio
import logging
import os
import tempfile
from pathlib import Path
from typing import Any

_log = logging.getLogger(__name__)

STT_MODEL = os.getenv("WHISPER_MODEL", "base.en")
STT_DEVICE = os.getenv("WHISPER_DEVICE", "cpu")
STT_COMPUTE = os.getenv("WHISPER_COMPUTE", "int8")
STT_BEAM_SIZE = max(1, int(os.getenv("WHISPER_BEAM_SIZE", "1")))

_whisper_model = None
_load_error: str | None = None


def _get_whisper():
    global _whisper_model, _load_error
    if _whisper_model is not None:
        return _whisper_model
    if _load_error is not None:
        raise RuntimeError(_load_error)
    try:
        from faster_whisper import WhisperModel

        _log.info(
            "Loading Whisper STT model=%s device=%s compute=%s",
            STT_MODEL,
            STT_DEVICE,
            STT_COMPUTE,
        )
        _whisper_model = WhisperModel(STT_MODEL, device=STT_DEVICE, compute_type=STT_COMPUTE)
        return _whisper_model
    except Exception as exc:
        _load_error = str(exc)
        raise RuntimeError(
            "faster-whisper not available (run uv sync; PyAV pin av<19 in pyproject.toml)"
        ) from exc


def _transcribe_sync(data: bytes, filename: str) -> dict[str, Any]:
    suffix = Path(filename or "utterance.webm").suffix or ".webm"
    with tempfile.NamedTemporaryFile(suffix=suffix, delete=False) as tmp:
        tmp.write(data)
        tmp_path = tmp.name

    language = None
    text = ""
    duration_sec = -1.0
    try:
        model = _get_whisper()
        segments, info = model.transcribe(tmp_path, beam_size=STT_BEAM_SIZE)
        language = getattr(info, "language", None)
        duration_sec = getattr(info, "duration", -1.0) or -1.0
        text = " ".join(seg.text.strip() for seg in segments).strip()
    finally:
        Path(tmp_path).unlink(missing_ok=True)

    if not text and len(data) > 1000:
        _log.warning(
            "STT empty transcript (%d bytes, suffix=%s, duration=%.2fs, lang=%s)",
            len(data),
            suffix,
            duration_sec,
            language,
        )
    return {"text": text, "language": language}


async def transcribe_upload(data: bytes, filename: str = "utterance.webm") -> dict[str, Any]:
    if not data:
        raise ValueError("empty audio")
    return await asyncio.to_thread(_transcribe_sync, data, filename)
