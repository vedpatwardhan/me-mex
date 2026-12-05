from unittest.mock import AsyncMock, patch

from fastapi.testclient import TestClient
from main import app

client = TestClient(app)


def test_voice_stt_transcribe_returns_text():
    with patch(
        "app.api.routes.local_stt.transcribe_upload",
        new=AsyncMock(return_value={"text": "hello world", "language": "en"}),
    ):
        res = client.post(
            "/api/voice/stt/transcribe",
            files={"audio": ("utterance.webm", b"fake", "audio/webm")},
        )
    assert res.status_code == 200
    assert res.json()["text"] == "hello world"


def test_voice_stt_empty_audio_400():
    res = client.post(
        "/api/voice/stt/transcribe",
        files={"audio": ("utterance.webm", b"", "audio/webm")},
    )
    assert res.status_code == 400
