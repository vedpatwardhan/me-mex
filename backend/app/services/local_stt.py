"""Local faster-whisper STT for voice rail (CPU, same defaults as former speech sidecar)."""

from __future__ import annotations

import asyncio
import logging
import os
import subprocess
import tempfile
from typing import Any

_log = logging.getLogger(__name__)

STT_MODEL = os.getenv("WHISPER_MODEL", "base.en")
STT_DEVICE = os.getenv("WHISPER_DEVICE", "cpu")
STT_COMPUTE = os.getenv("WHISPER_COMPUTE", "int8")
STT_BEAM_SIZE = max(1, int(os.getenv("WHISPER_BEAM_SIZE", "5")))
STT_LANGUAGE = os.getenv("WHISPER_LANGUAGE") or None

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
            "faster-whisper not available (run uv sync; install ffmpeg via brew)"
        ) from exc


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


def _transcribe_sync(data: bytes, filename: str) -> dict[str, Any]:
    suffix = ".wav"
    if filename and "." in filename:
        suffix = "." + filename.rsplit(".", 1)[-1].lower()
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
    return {"text": text, "language": language}


async def transcribe_upload(data: bytes, filename: str = "utterance.webm") -> dict[str, Any]:
    if not data:
        raise ValueError("empty audio")
    return await asyncio.to_thread(_transcribe_sync, data, filename)
