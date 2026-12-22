"""Offline unit tests for audio submitted by the CBALL workbench."""
import io
import json
import wave
from email.message import Message
from types import SimpleNamespace

import httpx
import pytest

from selfhost_models import cball as lab
from selfhost_models import cball_audio as audio
from selfhost_models.home_api import ApiError


ALL19 = lab.Binding("whisper-all19", "a" * 64, "test-run", "all19_hf")


def wav_bytes(*, rate=16000, channels=1, frames=1600):
    out = io.BytesIO()
    with wave.open(out, "wb") as wav:
        wav.setparams((channels, 2, rate, 0, "NONE", "not compressed"))
        wav.writeframes(bytes(frames * channels * 2))
    return out.getvalue()


def recording(data, *, last_crlf=True):
    # Model first, then the audio file, then the studio's transcription parameters.
    parts = [
        ("model", (None, ALL19.model)),
        ("model_version", (None, ALL19.model_version)),
        ("expected_runtime_id", (None, ALL19.runtime_id)),
        ("file", ("audio.wav", data, "audio/wav")),
        ("response_format", (None, "verbose_json")),
        ("segments", (None, '[{"start":0,"end":0.1,"speaker":"Adult"}]')),
        ("segment_mode", (None, "native_sentences")),
    ]
    request = httpx.Request("POST", "http://localhost/", files=parts)
    headers = Message()
    headers["Content-Type"] = request.headers["content-type"]
    # Some browsers end the final multipart boundary immediately after "--".
    body = request.read().removesuffix(b"\r\n")
    if last_crlf:
        body += b"\r\n"
    headers["Content-Length"] = str(len(body))
    return SimpleNamespace(headers=headers, rfile=io.BytesIO(body))


@pytest.mark.parametrize("last_crlf", [True, False])
def test_studio_fields_after_audio_are_preserved(last_crlf):
    wav = wav_bytes()
    request = recording(wav, last_crlf=last_crlf)
    target = io.BytesIO()
    fields, duration = audio.multipart(request, target)
    assert target.getvalue() == wav and duration == 0.1
    assert fields.pop("model") == ALL19.model
    assert fields.pop("model_version") == ALL19.model_version
    assert fields.pop("expected_runtime_id") == ALL19.runtime_id
    assert lab.prepare_audio(lab.TRANSCRIBE, fields, ALL19, duration) == {
        "segment_mode": "native_sentences",
        "segments": [{"start": 0, "end": 0.1, "speaker": "Adult"}],
    }


@pytest.mark.parametrize("params", [{"frames": 0}, {"rate": 48000}, {"channels": 2}],
                         ids=["empty", "not-resampled", "stereo"])
def test_invalid_recording_rejected_before_dispatch(params):
    with pytest.raises(ApiError) as caught:
        audio.multipart(recording(wav_bytes(**params)), io.BytesIO())
    error = caught.value
    assert error.status == 422 and error.body["error"]["code"] == "invalid_wav"
    assert error.body["error"]["dispatched"] is False


def test_all19_accepts_512_spans_ending_at_clip_duration():
    spans = [dict(start=i, end=i + 1, speaker="Overlap") for i in range(512)]
    fields = dict(response_format="verbose_json", segment_mode="native_sentences", segments=json.dumps(spans))
    assert lab.prepare_audio(lab.TRANSCRIBE, fields, ALL19, 512)["segments"] == spans


@pytest.mark.parametrize("start,end,speaker", [
    (-0.01, 1, "Adult"), (0, 0, "Adult"), (0, 1 + 1 / 16000, "Child"),
    (False, 1, "Child"), (0, 1, "unknown"),
])
def test_invalid_der_span_is_not_sent_to_all19(start, end, speaker):
    spans = [dict(start=start, end=end, speaker=speaker)]
    fields = dict(response_format="verbose_json", segments=json.dumps(spans))
    with pytest.raises(ApiError) as caught:
        lab.prepare_audio(lab.TRANSCRIBE, fields, ALL19, 1)
    assert caught.value.status == 422 and caught.value.body["error"]["code"] == "invalid_segments"


def test_suggestion_accepts_the_exact_absolute_extent_of_the_clip():
    fields = dict(start_sec="100", end_sec="130", audio_offset_sec="100")
    assert lab.prepare_audio(lab.SUGGEST, fields, ALL19, 30) == dict(
        start_sec=100, end_sec=130, audio_offset_sec=100)


@pytest.mark.parametrize("start,end", [
    ("99.999", "101"), ("100", "130.001"), ("101", "101"), ("nan", "102"), ("100", "inf"),
])
def test_suggestion_rejects_out_of_bounds_or_nonfinite_times(start, end):
    fields = dict(start_sec=start, end_sec=end, audio_offset_sec="100")
    with pytest.raises(ApiError) as caught:
        lab.prepare_audio(lab.SUGGEST, fields, ALL19, 30)
    assert caught.value.status == 422 and caught.value.body["error"]["code"] == "segment_out_of_bounds"
