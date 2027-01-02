"""Local faster-whisper STT for voice rail — raw WebM upload, reference-style decode."""

from __future__ import annotations

import asyncio
import logging
import os
import tempfile
import time
from pathlib import Path
from typing import Any

_log = logging.getLogger(__name__)

STT_MODEL = os.getenv("WHISPER_MODEL", "base.en")
STT_DEVICE = os.getenv("WHISPER_DEVICE", "cpu")
STT_COMPUTE = os.getenv("WHISPER_COMPUTE", "int8")
STT_BEAM_SIZE = max(1, int(os.getenv("WHISPER_BEAM_SIZE", "1")))
# Opt-in: set WHISPER_STT_SAVE_DIR (e.g. .dev-stack/stt-captures) to keep uploads for debugging.
STT_SAVE_DIR = os.getenv("WHISPER_STT_SAVE_DIR", "").strip()
# Peak-normalize decoded mic audio below this (browser WebM can decode very quiet).
STT_NORM_BELOW_PEAK = float(os.getenv("WHISPER_STT_NORM_BELOW_PEAK", "0.15"))

_whisper_model = None
_load_error: str | None = None


def _get_whisper():
    """Load and cache the singleton ``WhisperModel`` (faster-whisper) for the voice rail."""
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


def _maybe_save_upload(data: bytes, suffix: str) -> Path | None:
    """Optionally persist raw upload bytes when ``WHISPER_STT_SAVE_DIR`` is set."""
    if not STT_SAVE_DIR:
        return None
    out_dir = Path(STT_SAVE_DIR).expanduser()
    out_dir.mkdir(parents=True, exist_ok=True)
    out_path = out_dir / f"utterance-{int(time.time() * 1000)}{suffix}"
    out_path.write_bytes(data)
    _log.info("STT debug save %s (%d bytes)", out_path, len(data))
    return out_path


def _prepare_waveform(tmp_path: str):
    """Decode uploaded audio to float waveform and peak-normalize quiet browser WebM."""
    import numpy as np
    from faster_whisper import decode_audio

    audio = decode_audio(tmp_path)
    peak = float(np.max(np.abs(audio))) if audio.size else 0.0
    rms = float(np.sqrt(np.mean(audio.astype(np.float64) ** 2))) if audio.size else 0.0
    if 0.0 < peak < STT_NORM_BELOW_PEAK:
        audio = (audio * (0.95 / peak)).astype(np.float32)
        peak = float(np.max(np.abs(audio)))
    return audio, peak, rms


def _transcribe_sync(data: bytes, filename: str) -> dict[str, Any]:
    """Blocking STT path: write temp file, decode, run Whisper, return text and language."""
    suffix = Path(filename or "utterance.webm").suffix or ".webm"
    _maybe_save_upload(data, suffix)
    with tempfile.NamedTemporaryFile(suffix=suffix, delete=False) as tmp:
        tmp.write(data)
        tmp_path = tmp.name

    language = None
    text = ""
    duration_sec = -1.0
    peak = 0.0
    rms = 0.0
    stt_start = time.perf_counter()
    try:
        audio, peak, rms = _prepare_waveform(tmp_path)
        model = _get_whisper()
        segments, info = model.transcribe(audio, beam_size=STT_BEAM_SIZE)
        language = getattr(info, "language", None)
        duration_sec = getattr(info, "duration", -1.0) or -1.0
        text = " ".join(seg.text.strip() for seg in segments).strip()
    finally:
        Path(tmp_path).unlink(missing_ok=True)
        from app.services.phase_timing import log_phase

        log_phase(
            "voice",
            "stt_transcribe",
            (time.perf_counter() - stt_start) * 1000,
            audio_bytes=len(data),
            transcript_chars=len(text),
            audio_duration_sec=duration_sec,
            language=language,
        )

    if not text and len(data) > 1000:
        _log.warning(
            "STT empty transcript (%d bytes, suffix=%s, duration=%.2fs, lang=%s, peak=%.4f, rms=%.4f)",
            len(data),
            suffix,
            duration_sec,
            language,
            peak,
            rms,
        )
    return {"text": text, "language": language}


async def transcribe_upload(data: bytes, filename: str = "utterance.webm") -> dict[str, Any]:
    """Transcribe multipart audio from ``POST /api/voice/stt/transcribe`` without blocking the event loop.

    Args:
        data: Raw WebM (or other) bytes from MediaRecorder.
        filename: Original filename; used to pick a temp suffix.

    Returns:
        Dict with ``text`` and detected ``language``.

    Raises:
        ValueError: Empty payload.
        RuntimeError: Whisper model failed to load.
    """
    if not data:
        raise ValueError("empty audio")
    return await asyncio.to_thread(_transcribe_sync, data, filename)
