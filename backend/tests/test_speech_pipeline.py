"""test_fixture: service selection, loopback API contract and versioned evidence."""
import asyncio
import subprocess
from threading import Event

import httpx
import pytest
from fastapi.testclient import TestClient

from app import pipeline, soundtrack, subtitle_track
from app.api_transcription import ApiTranscriber, ApiTranscriptionError
from app.database import build_session_factory
from app.live_progress import TaskProgress
from app.main import create_app
from app.media import media_executable
from app.models import AudioProfile, TranscriptSegment, VideoAnalysis
from app.resources import configured_transcriber
from app.runtime_settings import RuntimeSettings
from app.transcription import FasterWhisperTranscriber
from app.worker import PrerequisiteMissing, TaskPaused


def configuration(**overrides):
    values = dict(OPENAI_BASE_URL="https://analysis.invalid/v1", OPENAI_MODEL="test_fixture_vision",
                  OPENAI_API_KEY="fixture-analysis", LOCAL_MODEL="test_fixture_local",
                  ASR_BASE_URL="https://speech.invalid/v1", ASR_API_KEY="fixture-speech",
                  performance_mode="low_memory")
    return RuntimeSettings(**{**values, **overrides})


@pytest.mark.parametrize("options,host,model,key", [
    ({}, "analysis.invalid", "test_fixture_vision", "Bearer fixture-analysis"),
    ({"ASR_MODEL": "test_fixture_asr"}, "analysis.invalid", "test_fixture_asr", "Bearer fixture-analysis"),
    ({"model_provider": "local"}, "127.0.0.1", "test_fixture_local", None),
    ({"model_provider": "local", "ASR_MODEL": "test_fixture_asr"}, "127.0.0.1", "test_fixture_asr", None),
    ({"model_provider": "codex", "asr_mode": "custom", "ASR_MODEL": "test_fixture_asr"},
     "speech.invalid", "test_fixture_asr", "Bearer fixture-speech"),
    ({"ASR_BASE_URL": "http://localhost:8080/v1", "asr_mode": "custom",
      "ASR_MODEL": "test_fixture_asr", "ASR_API_KEY": None}, "localhost", "test_fixture_asr", None),
])
def test_probe_uses_only_selected_saved_endpoint(tmp_path, monkeypatch, options, host, model, key):
    sent = []

    def handle(transport, request):
        assert request.url.host == host and request.url.path == "/v1/audio/transcriptions"
        assert request.headers.get("Authorization") == key
        data = request.read()
        assert b'name="model"\r\n\r\n' + model.encode() + b"\r\n" in data
        assert b"RIFF" in data and b"\0" * 32000 in data
        sent.append(True)
        return httpx.Response(200, json={"segments": [], "text": ""})

    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", handle)
    token = "test_fixture_speech_probe_token"
    app = create_app(tmp_path, token)
    with TestClient(app) as client:
        assert client.post("/api/settings/asr-test").status_code in (401, 403)
        client.headers["X-Analyst-Token"] = token
        body = configuration(**options).model_dump(exclude={"OPENAI_API_KEY", "ASR_API_KEY"})
        body.update(OPENAI_API_KEY="fixture-analysis", ASR_API_KEY=options.get("ASR_API_KEY", "fixture-speech"))
        assert client.post("/api/settings", json=body).status_code == 200
        assert not sent
        response = client.post("/api/settings/asr-test")
        assert response.status_code == 200 and "静音" in response.json()["message"]
        assert "fixture-" not in response.text and sent == [True]


def test_follow_login_never_uses_api_keys_and_custom_never_borrows_them():
    for provider in ("chatgpt", "codex"):
        local = configured_transcriber(configuration(model_provider=provider))
        assert isinstance(local, FasterWhisperTranscriber) and local.model_name == "tiny"
    assert isinstance(configured_transcriber(configuration(asr_mode="local")), FasterWhisperTranscriber)
    for overrides in ({"ASR_MODEL": ""}, {"ASR_MODEL": "fixture", "ASR_API_KEY": None},
                      {"ASR_MODEL": "fixture", "ASR_BASE_URL": ""}):
        with pytest.raises(PrerequisiteMissing, match="语音"):
            configured_transcriber(configuration(asr_mode="custom", **overrides))


def test_unusable_probe_reports_safe_error_without_fallback(tmp_path, monkeypatch):
    def reject(transport, request):
        return httpx.Response(400, json={"error": "test_fixture_do_not_echo"})

    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", reject)
    token = "test_fixture_probe_token"
    with TestClient(create_app(tmp_path, token), headers={"X-Analyst-Token": token}) as client:
        assert client.post("/api/settings", json={"model_provider":"local", "LOCAL_MODEL":"test_fixture",
                                                  "asr_mode":"follow"}).status_code == 200
        result = client.post("/api/settings/asr-test")
        assert result.status_code == 400 and "test_fixture" not in result.text and "时间戳" in result.text
        assert client.post("/api/settings", json={"asr_mode":"local"}).status_code == 200
        result = client.post("/api/settings/asr-test")
        assert result.status_code == 400 and "Whisper" in result.text


@pytest.mark.asyncio
async def test_audio_api_overlaps_ocr_and_music_and_preserves_versions(tmp_path, monkeypatch):
    source = tmp_path / "test_fixture.mp4"
    subprocess.run([media_executable("ffmpeg"), "-v", "error", "-nostdin", "-f", "lavfi",
                    "-i", "color=c=blue:s=160x90:d=2", "-f", "lavfi", "-i", "sine=duration=2",
                    "-c:v", "mpeg4", "-c:a", "aac", str(source)], check=True, timeout=20)
    ocr, api, music = Event(), Event(), Event()
    requests = []

    def recognize(transport, request):
        api.set()
        assert ocr.wait(3) and music.wait(3)
        assert request.url.host == "analysis.invalid" and b"RIFF" in request.read()
        requests.append(request.url.path)
        return httpx.Response(200, json={"segments":[{"start":1.1, "end":1.8, "text":"语音"}]})

    def detect(path):
        music.set()
        assert api.wait(3) and path.is_file()
        return [(0.9, 0, 0, 0)] * 5, 2000

    async def screen(*args, low_memory):
        ocr.set()
        assert low_memory and await asyncio.to_thread(api.wait, 3)
        return [subtitle_track.Cue(0, 900, "画面文字", "ocr")]

    class Generator:
        model = "test_fixture_analysis"

        async def generate(self, rows):
            assert [item.text for item in rows] == ["画面文字", "语音"]
            return dict(summary="测试摘要", summary_segment_ids=[1], primary_domain="测试", secondary_topics=[],
                        content_format="测试", key_claims=[], explicitly_stated_preferences=[])

    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", recognize)
    monkeypatch.setattr(subtitle_track, "screen", screen)
    monkeypatch.setattr(soundtrack, "detect", detect)
    factory, engine = build_session_factory(tmp_path / "app")
    progress = TaskProgress()

    async def run(**changes):
        return await pipeline.analyze_local_file(source, factory, tmp_path / "audio",
            configured_transcriber(configuration(**changes)), Generator(), provenance="test_fixture")

    try:
        with progress.run("fixture"):
            first = await run()
        events = (await progress.read("fixture", 0, 0))["events"]
        assert [(e["text"], e["start_ms"]) for e in events if e["kind"] == "asr"] == [("语音", 1100)]
        assert not any("tiny" in e["text"] for e in events)
        assert (await run(OPENAI_API_KEY="fixture-rotated")).reused_analysis
        assert len(requests) == 1
        second = await run(ASR_MODEL="test_fixture_override")
        assert first.transcript_version != second.transcript_version and len(requests) == 2
        with factory() as session:
            assert session.query(AudioProfile).count() == 2
            assert session.query(TranscriptSegment).count() == 6  # two raw + two merged pairs
            for report in session.query(VideoAnalysis).all():
                anchor = report.result["summary_evidence"][0]
                assert report.result["provenance"] == "test_fixture"
                assert (anchor["start_ms"], anchor["end_ms"]) == (1100, 1800)
        assert not list((tmp_path / "audio").glob("*.wav"))
    finally:
        engine.dispose()


@pytest.mark.asyncio
@pytest.mark.parametrize("error", [TaskPaused, ApiTranscriptionError])
async def test_asr_failure_and_pause_propagate_through_concurrent_readers(tmp_path, monkeypatch, error):
    path = tmp_path / "fixture.wav"
    transcriber = configured_transcriber(configuration())
    assert isinstance(transcriber, ApiTranscriber)
    checkpoints = []

    def transcribe(audio, *, checkpoint):
        checkpoint()
        checkpoints.append("first")
        checkpoint()
        pytest.fail("uploaded the second chunk")

    async def check():
        if checkpoints:
            raise error("test_fixture")

    monkeypatch.setattr(transcriber, "transcribe", transcribe)
    monkeypatch.setattr(soundtrack, "detect", lambda path: ([], 1000))
    monkeypatch.setattr(pipeline, "extract_audio", lambda *args: path.touch() or path)
    with pytest.raises(error):
        await pipeline._prepare_tracks("fixture", path, {"format":{"duration":1}}, transcriber,
                                       False, True, None, check, None)
    assert checkpoints == ["first"] and not path.exists()
