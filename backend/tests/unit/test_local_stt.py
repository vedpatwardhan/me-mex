from unittest.mock import MagicMock, patch

from app.services import local_stt


def test_transcribe_sync_joins_segments():
    seg1 = MagicMock()
    seg1.text = " hello "
    seg2 = MagicMock()
    seg2.text = "world"
    info = MagicMock()
    info.language = "en"
    info.duration = 5.0

    mock_model = MagicMock()
    mock_model.transcribe.return_value = ([seg1, seg2], info)

    import numpy as np

    fake_audio = np.zeros(16000, dtype=np.float32)

    with (
        patch.object(local_stt, "_prepare_waveform", return_value=(fake_audio, 0.5, 0.1)),
        patch.object(local_stt, "_get_whisper", return_value=mock_model),
    ):
        result = local_stt._transcribe_sync(b"\x00" * 2000, "utterance.webm")

    assert result["text"] == "hello world"
    assert result["language"] == "en"
    mock_model.transcribe.assert_called_once()
    assert mock_model.transcribe.call_args[1]["beam_size"] == local_stt.STT_BEAM_SIZE
