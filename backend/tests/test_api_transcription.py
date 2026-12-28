"""test_fixture: synthetic PCM and MockTransport only. No real API or media."""
from io import BytesIO
import json
import logging
import wave

import httpx
import pytest

from app import api_transcription as api
from app.api_transcription import ApiTranscriber, ApiTranscriptionError
from app.transcription import AsrSegment, PCM_RATE
from app.worker import TaskPaused


BASE = "https://speech.test.invalid/v1"
KEY = "test_fixture_speech_secret"


def mock_api(monkeypatch, handler):
    client = httpx.Client

    def create(**kwargs):
        assert kwargs["follow_redirects"] is False
        assert kwargs["trust_env"] is False
        return client(transport=httpx.MockTransport(handler), **kwargs)

    monkeypatch.setattr(httpx, "Client", create)


def fixture_wav(tmp_path, seconds=1, rate=PCM_RATE):
    path = tmp_path / "private_test_fixture.wav"
    with wave.open(str(path), "wb") as audio:
        audio.setparams((1, 2, rate, 0, "NONE", "not compressed"))
        for i in range(seconds):
            audio.writeframesraw(i.to_bytes(2, "little") * rate)
    return path


def read_pcm(request):
    body = request.content
    assert b'filename="audio.wav"' in body and b"private_test_fixture" not in body
    assert b"audio/wav" in body and b"verbose_json" in body
    assert b'name="timestamp_granularities[]"\r\n\r\nsegment' in body
    assert b'name="timestamp_granularities[]"\r\n\r\nword' in body
    with wave.open(BytesIO(body[body.index(b"RIFF"):]), "rb") as source:
        assert (source.getnchannels(), source.getsampwidth(), source.getframerate()) == (1, 2, PCM_RATE)
        return source.getnframes(), source.readframes(1)


def test_uploads_only_disjoint_audio_with_exact_offsets_and_reports_before_next_request(tmp_path, monkeypatch):
    path = fixture_wav(tmp_path, seconds=302)
    events, uploads, checkpoints = [], [], []
    monkeypatch.setattr(api, "emit", lambda kind, text, **fields: events.append((kind, text, fields)))

    def handle(request):
        assert request.method == "POST" and str(request.url) == BASE + "/audio/transcriptions"
        assert request.headers["Authorization"] == f"Bearer {KEY}"
        assert KEY.encode() not in request.content and b"whisper-1" in request.content
        assert "Cookie" not in request.headers
        uploads.append(read_pcm(request))
        assert len(uploads) == len(checkpoints)
        if len(uploads) == 1:
            return httpx.Response(200, json={
                "segments": [{"id": 657, "start": 298.5, "end": 299, "text": "第一"},
                             {"id": 23, "start": 299, "end": 300.02, "text": "第二"}],
                "words": [{"start": 298.52, "end": 298.82, "word": "第一"},
                          {"start": 298.9, "end": 299.1, "word": "第二"}], "language": "zh",
            }, headers={"Set-Cookie": "test_fixture=one"})
        assert [ev[1] for ev in events if ev[0] == "asr"] == ["第一", "第二"]
        return httpx.Response(200, json={
            "segments": [{"start": 0, "end": 0.9, "text": "第二",
                          "words": [{"start": 0.04, "end": 0.8, "word": "第二"}]}],
        })

    mock_api(monkeypatch, handle)
    engine = ApiTranscriber(BASE + "/", "whisper-1", KEY, low_memory=True)
    result = engine.transcribe(path, checkpoint=lambda: checkpoints.append(True))
    assert uploads == [(300 * PCM_RATE, b"\0\0"), (2 * PCM_RATE, (300).to_bytes(2, "little"))]
    assert result.language == "zh" and result.model_version == engine.model_version
    assert result.segments == (
        AsrSegment(0, 298500, 299000, "第一", ((298520, 298820, "第一"),)),
        AsrSegment(1, 299000, 300000, "第二", ((298900, 299100, "第二"),)),
        AsrSegment(2, 300000, 300900, "第二", ((300040, 300800, "第二"),)),
    )
    assert events[-1] == ("asr", "第二", {"start_ms": 300000, "end_ms": 300900})
    assert KEY not in repr(events) and BASE not in repr(events)


def test_identity_excludes_credentials_and_distinguishes_service_and_model():
    engine = ApiTranscriber(BASE, "test_fixture", KEY, low_memory=True)
    assert engine.low_memory
    assert "test_fixture" in engine.model_version and KEY not in engine.model_version
    assert "speech.test.invalid" not in engine.model_version
    assert engine.model_version == ApiTranscriber(BASE + "/", "test_fixture", "different").model_version
    assert engine.model_version != ApiTranscriber(BASE + "/two", "test_fixture", KEY).model_version
    assert engine.model_version != ApiTranscriber(BASE, "different", KEY).model_version


def test_probe_only_uploads_silence_and_makes_no_accuracy_claim(monkeypatch):
    def handle(request):
        assert request.url.host == "localhost" and "Authorization" not in request.headers
        assert request.extensions["timeout"]["read"] <= 20
        assert read_pcm(request) == (PCM_RATE, b"\0\0")
        assert bytes(2 * PCM_RATE) in request.content
        return httpx.Response(200, json={"text": "", "segments": []})

    mock_api(monkeypatch, handle)
    message = ApiTranscriber("http://localhost:8000/v1", "test_fixture").test_connection()
    assert "静音" in message and "未验证" in message and "时间戳" in message


@pytest.mark.parametrize("payload", [
    {"text": "无时间戳"}, {"text": "文本", "segments": []}, {"words": [{}], "segments": []},
    {"segments": [{"start": False, "end": 0.5, "text": "布尔值"}]},
    {"segments": [{"start": 0, "end": 40, "text": "越界"}]},
    {"segments": [{"start": 0.9, "end": 0.1, "text": "倒序"}]},
    {"segments": [{"start": 0, "end": 0.1, "text": " "}]},
    {"segments": [{"start": 0, "end": 0.9, "text": "甲"}, {"start": 0.5, "end": 1, "text": "乙"}]},
    {"segments": [{"start": 0, "end": 0.3, "text": "甲"}],
     "words": [{"start": 0.6, "end": 0.8, "word": "错位"}]},
])
def test_missing_or_invalid_evidence_does_not_emit_a_partial_chunk(tmp_path, monkeypatch, payload):
    events = []
    monkeypatch.setattr(api, "emit", lambda kind, *a, **kw: events.append(kind))
    mock_api(monkeypatch, lambda request: httpx.Response(200, json=payload))
    with pytest.raises(ApiTranscriptionError, match="时间|分段"):
        ApiTranscriber(BASE, "test_fixture", KEY).transcribe(fixture_wav(tmp_path))
    assert "asr" not in events


@pytest.mark.parametrize("code", [307, 400, 401, 429, 503, "timeout", "invalid-json", "excess"])
def test_failure_is_sanitized_and_never_retried_or_redirected(monkeypatch, code):
    calls = []

    def handle(request):
        calls.append(request.url)
        if code == "timeout":
            raise httpx.ReadTimeout(KEY + BASE)
        if code == "invalid-json":
            return httpx.Response(200, content=KEY.encode())
        if code == "excess":
            return httpx.Response(200, content=b"X" * (api.MAX_RESPONSE_BYTES + 1))
        return httpx.Response(code, text=KEY, headers={"Location": "https://other.invalid"})

    mock_api(monkeypatch, handle)
    with pytest.raises(ApiTranscriptionError) as error:
        ApiTranscriber(BASE, "test_fixture", KEY).test_connection()
    assert KEY not in str(error.value) and "invalid" not in str(error.value)
    assert len(calls) == 1
    if code == 400:
        assert "时间戳" in str(error.value) and "高级设置" in str(error.value)


def test_checkpoint_prevents_the_next_upload(tmp_path, monkeypatch):
    monkeypatch.setattr(api, "CHUNK_FRAMES", PCM_RATE)
    calls = []

    def handle(request):
        calls.append(request.url)
        return httpx.Response(200, json={"segments": []})

    def checkpoint():
        if calls:
            raise TaskPaused()

    mock_api(monkeypatch, handle)
    with pytest.raises(TaskPaused):
        ApiTranscriber(BASE, "test_fixture", KEY).transcribe(fixture_wav(tmp_path, 2), checkpoint=checkpoint)
    assert len(calls) == 1


def test_invalid_audio_stops_before_upload(tmp_path, monkeypatch):
    mock_api(monkeypatch, lambda request: pytest.fail("unexpected request"))
    engine = ApiTranscriber(BASE, "test_fixture", KEY)
    with pytest.raises(ApiTranscriptionError, match="PCM16"):
        engine.transcribe(fixture_wav(tmp_path, rate=8000))
    monkeypatch.setattr(api, "MAX_FRAMES", PCM_RATE)
    with pytest.raises(ApiTranscriptionError, match="拆分"):
        engine.transcribe(fixture_wav(tmp_path, 2))
    path = fixture_wav(tmp_path)
    path.write_bytes(path.read_bytes()[:-2])
    with pytest.raises(ApiTranscriptionError, match="不完整"):
        engine.transcribe(path)


@pytest.mark.parametrize("text", ["echo " + KEY, BASE, "\ud800"])
def test_no_config_echo_or_invalid_text_reaches_preview(tmp_path, monkeypatch, caplog, text):
    payload = {"segments": [{"start": 0, "end": 0.8, "text": text}]}
    mock_api(monkeypatch, lambda request: httpx.Response(200, content=json.dumps(payload).encode()))
    events = []
    monkeypatch.setattr(api, "emit", lambda kind, *a, **kw: events.append(kind))
    caplog.set_level(logging.INFO, logger="httpx")
    with pytest.raises(ApiTranscriptionError) as error:
        ApiTranscriber(BASE, "test_fixture", KEY).transcribe(fixture_wav(tmp_path))
    assert "asr" not in events
    logging.getLogger("httpx").info("test_fixture after request")
    assert "test_fixture after request" in caplog.text
    assert BASE not in caplog.text + str(error.value) and KEY not in caplog.text + str(error.value)


def test_timed_segments_work_without_word_level_output(tmp_path, monkeypatch):
    payload = {"segments": [{"start": 0, "end": 0.8, "text": "语音", "words": None}]}
    mock_api(monkeypatch, lambda request: httpx.Response(200, json=payload))
    engine = ApiTranscriber(BASE, "test_fixture", KEY)
    assert engine.transcribe(fixture_wav(tmp_path)).segments == (AsrSegment(0, 0, 800, "语音"),)
