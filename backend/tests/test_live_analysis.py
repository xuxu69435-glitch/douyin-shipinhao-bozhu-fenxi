"""test_fixture streams, no external models, accounts or production media."""
import asyncio
import json
import subprocess
import time
from threading import Event
from types import SimpleNamespace

import httpx
import pytest
from fastapi.testclient import TestClient

from app import frame_sampling, pipeline, resources, subtitle_track
from app.insights import LocalInsightGenerator
from app.live_progress import TaskProgress, bind_video, emit
from app.main import create_app
from app.model_stream import chat_completion, DraftPreview
from app.transcription import AsrResult


@pytest.mark.asyncio
async def test_poll_from_thread_overflow_resume_and_isolation():
    streams = TaskProgress()
    with streams.run("a"):
        before = await streams.read("a", 0, 0)
        pending = asyncio.create_task(streams.read("a", before["cursor"], 1000))
        await asyncio.sleep(0)
        bind_video("first", "合成样本")
        await asyncio.to_thread(emit, "asr", "第一句", 35, 730)
        rows = (await pending)["events"]
        assert len(rows) == 1 and rows[0]["video_id"] == "first" and rows[0]["start_ms"] == 35
        for i in range(340):
            emit("ocr", str(i))
        ring = await streams.read("a", before["cursor"], 0)
        assert ring["reset"] and len(ring["events"]) == 320
        assert not (await streams.read("b", 0, 0))["events"]
    assert not (await streams.read("a", ring["cursor"], 1000))["events"]
    with streams.run("a"):
        fresh = await streams.read("a", ring["cursor"], 0)
        assert fresh["reset"] and len(fresh["events"]) == 1
        assert fresh["events"][0]["video_id"] == ""
    for i in range(8):
        with streams.run(str(i)):
            pass
    assert not (await streams.read("a", 0, 0))["events"]


def test_authenticated_task_api_reports_before_finish(tmp_path):
    release = Event()
    started = Event()
    async def process(task_id, control):
        bind_video("test_fixture", "示例")
        await asyncio.to_thread(emit, "asr", "准备中", 0, 500)
        started.set()
        await asyncio.to_thread(release.wait, 5)
    token = "test_fixture_progress_only"
    auth = {"X-Analyst-Token": token}
    with TestClient(create_app(tmp_path, token, processor=process)) as client:
        task = client.post("/api/tasks", headers=auth, json={
            "input_text": "https://www.douyin.com/video/7000000000000000000"}).json()
        path = f"/api/tasks/{task['id']}/progress"
        try:
            assert started.wait(3)
            assert client.get(path).status_code == 401
            assert client.get("/api/tasks/missing/progress", headers=auth).status_code == 404
            assert client.get(path + "?wait_ms=16000", headers=auth).status_code == 422
            reply = client.get(path, headers=auth)
            assert reply.headers["Cache-Control"] == "no-store"
            assert reply.json()["events"][-1]["text"] == "准备中"
            assert client.get(path.removesuffix("/progress"), headers=auth).json()["status"] == "running"
        finally:
            release.set()


def _event(delta, reason=None):
    value = {"choices": [{"delta": delta, "finish_reason": reason}]}
    return ("data: " + json.dumps(value) + "\n\n").encode()


@pytest.mark.asyncio
async def test_local_stream_previews_only_public_fields_before_completion(monkeypatch):
    streams = TaskProgress()
    draft = dict(summary="实时摘要", summary_segment_ids=[0], primary_domain="测试",
                 secondary_topics=[], content_format="演示", key_claims=[], explicitly_stated_preferences=[])
    class Chunks(httpx.AsyncByteStream):
        async def __aiter__(self):
            yield _event({"reasoning_content": "private", "content": '{"summary":"实时'})
            assert (await streams.read("task", 0, 0))["events"][-1]["text"] == "实时"
            yield _event({"content": '摘要",' + json.dumps(draft).split(",", 1)[1]}, "stop")
            yield b'data: {"choices":[],"usage":{"completion_tokens":23}}\n\ndata: [DONE]\n\n'

    def serve(request):
        assert json.loads(request.content)["stream"] and "authorization" not in request.headers
        return httpx.Response(200, headers={"content-type": "text/event-stream"}, stream=Chunks())
    model = LocalInsightGenerator("http://localhost:11434/v1", "test_fixture")
    monkeypatch.setattr(model, "_client", lambda timeout: httpx.AsyncClient(transport=httpx.MockTransport(serve)))
    with streams.run("task"):
        result = await model.generate([SimpleNamespace(segment_id=0, start_ms=0, end_ms=1, text="测试")])
    events = (await streams.read("task", 0, 0))["events"]
    assert "private" not in str(events) and model.last_run["completion_tokens"] == 23
    assert "".join(e["text"] for e in events if e["kind"] == "model") == "实时摘要"
    assert events[-1]["kind"] == "summary" and result["summary"] == events[-1]["text"]


@pytest.mark.asyncio
async def test_preview_handles_escape_boundaries_without_parsing_nested_summary():
    updates = TaskProgress()
    with updates.run("fixture"):
        preview = DraftPreview()
        for c in json.dumps({"other": {"summary": "private"}, "summary": '中文"🤗',
                             "propagation": {"thesis": "公开结论"}}):
            preview.feed(c)
    data = await updates.read("fixture", 0, 0)
    assert "".join(row["text"] for row in data["events"] if row["kind"] == "model") == '中文"🤗\n传播结构 · 公开结论\n'


@pytest.mark.asyncio
@pytest.mark.parametrize("reason", [None, "length", "content_filter"])
async def test_partial_stream_rejected_even_when_json_looks_valid(reason):
    response = httpx.Response(200, headers={"content-type": "text/event-stream"},
                              content=_event({"content": "{}"}, reason))
    with pytest.raises(ValueError):
        await chat_completion(response)


@pytest.mark.asyncio
@pytest.mark.parametrize("low", [True, False])
async def test_branches_overlap_and_do_not_delete_live_audio(tmp_path, monkeypatch, low):
    ocr, asr, frame = Event(), Event(), Event()
    done = []
    audio = tmp_path / "test_fixture.wav"
    def extract(path, wav, info):
        wav.touch()
        return wav
    def transcribe(wav):
        asr.set()
        assert ocr.wait(2)
        if not low:
            assert frame.wait(2)
        assert wav.exists()
        done.append("asr")
        return AsrResult("test_fixture", ())
    async def screen(*args, **kwargs):
        ocr.set()
        assert await asyncio.to_thread(asr.wait, 2)
        done.append("ocr")
        return []
    async def frames(*args, **kwargs):
        if low:
            assert sorted(done) == ["asr", "ocr"]
        frame.set()
        return "test_fixture"
    monkeypatch.setattr(subtitle_track, "screen", screen)
    monkeypatch.setattr(pipeline, "extract_audio", extract)
    monkeypatch.setattr(frame_sampling, "sample_video", frames)
    tracks = await pipeline._prepare_tracks("fixture", audio, {"format": {"duration": 3}},
        SimpleNamespace(low_memory=low, transcribe=transcribe), True, False, tmp_path, None, None)
    assert tracks[-1] == "test_fixture" and not audio.exists()


@pytest.mark.asyncio
async def test_embedded_full_coverage_avoids_ocr_and_asr(tmp_path, monkeypatch):
    cues = [subtitle_track.Cue(0, 1000, "已有字幕", "embedded")]
    monkeypatch.setattr(subtitle_track, "embedded", lambda *a: cues)
    monkeypatch.setattr(subtitle_track, "screen", lambda *a, **k: pytest.fail("OCR"))
    monkeypatch.setattr(pipeline, "extract_audio", lambda *a: pytest.fail("ASR"))
    tracks = await pipeline._prepare_tracks("fixture", tmp_path/"audio", {"format": {"duration": 1}},
                                            None, True, False, None, None, None)
    assert tracks == (cues, None, None, None, None)


def test_resources_cpu_and_cgroup_limits(tmp_path, monkeypatch):
    monkeypatch.setattr(resources.os, "cpu_count", lambda: 2)
    assert resources.low_memory_enabled("auto") and not resources.low_memory_enabled("standard")
    monkeypatch.setattr(resources.os, "cpu_count", lambda: 8)
    monkeypatch.setattr(resources, "_physical_memory", lambda: 2 * 1024**3)
    assert resources.low_memory_enabled("auto")
    assert resources.low_memory_enabled("low_memory")
    (tmp_path / "memory.max").write_text("max")
    (tmp_path / "cpu.max").write_text("max 100000")
    assert not resources._small_container(tmp_path)
    (tmp_path / "cpu.max").write_text("200000 100000")
    assert resources._small_container(tmp_path)
    (tmp_path / "cpu.max").write_text("400000 100000")
    (tmp_path / "memory.max").write_text(str(2 * 1024**3))
    assert resources._small_container(tmp_path)


@pytest.mark.asyncio
async def test_unsupported_sse_retries_non_stream_once_on_same_endpoint(monkeypatch):
    requests = []
    def handler(request):
        requests.append(json.loads(request.content))
        assert "authorization" not in request.headers
        if len(requests) == 1:
            return httpx.Response(422, json={"error": "unsupported stream_options"})
        draft = dict(summary="测试", summary_segment_ids=[0], primary_domain="测试", secondary_topics=[],
                     content_format="测试", key_claims=[], explicitly_stated_preferences=[])
        return httpx.Response(200, json={"choices": [{"message": {"content": json.dumps(draft)}}]})
    model = LocalInsightGenerator("http://localhost:11434/v1", "test_fixture")
    monkeypatch.setattr(model, "_client", lambda timeout: httpx.AsyncClient(transport=httpx.MockTransport(handler)))
    await model.generate([SimpleNamespace(segment_id=0, start_ms=0, end_ms=1, text="测试")])
    assert requests[0]["stream"] and "stream" not in requests[1]
    assert requests[0]["messages"] == requests[1]["messages"]
    assert len(requests) == model.last_run["requests"] == 2


@pytest.mark.asyncio
async def test_local_experiment_uses_selected_client_without_cloud_key(monkeypatch):
    from app.experiment import ask
    def handler(request):
        assert str(request.url) == "http://localhost:11434/v1/chat/completions"
        assert "authorization" not in request.headers
        return httpx.Response(200, json={"choices": [{"message": {"content": '{"choice":1}'}}]})
    model = LocalInsightGenerator("http://localhost:11434/v1", "test_fixture", vision=True)
    monkeypatch.setattr(model, "_client", lambda timeout: httpx.AsyncClient(transport=httpx.MockTransport(handler)))
    assert await ask(model, []) == ('{"choice":1}', {})


@pytest.mark.asyncio
async def test_cancel_waits_for_native_audio_user(tmp_path):
    started, release = Event(), Event()
    def reader(path):
        started.set()
        assert release.wait(3)
        assert path.is_file()
    path = tmp_path / "fixture.wav"
    path.touch()
    job = asyncio.create_task(pipeline._audio_thread(reader, path))
    assert await asyncio.to_thread(started.wait, 2)
    job.cancel()
    await asyncio.sleep(0)
    assert not job.done()
    release.set()
    with pytest.raises(asyncio.CancelledError):
        await job


def test_import_to_verified_report_observes_model_draft_while_running(tmp_path, monkeypatch):
    """Real FFmpeg and single worker, synthetic video and a gated test_fixture SSE model."""
    from app import local_processor
    from app.media import media_executable
    from app.evidence import assert_analysis_integrity
    from app.models import VideoAnalysis

    path = tmp_path / "fixture.mp4"
    subs = tmp_path / "fixture.srt"
    subs.write_text("1\n00:00:00,000 --> 00:00:02,000\n合成字幕\n", encoding="utf8")
    subprocess.run([media_executable("ffmpeg"), "-v", "error", "-nostdin", "-f", "lavfi",
                    "-i", "color=c=black:s=160x90:d=2", "-i", str(subs),
                    "-c:v", "mpeg4", "-c:s", "mov_text", str(path)], check=True, timeout=20)
    release, waiting = Event(), Event()
    async def fixture_analysis(**kwargs):
        assert kwargs["transcriber"].model_name == "tiny"
        return await pipeline.analyze_media(**kwargs, provenance="test_fixture")
    monkeypatch.setattr(local_processor, "analyze_media", fixture_analysis)

    class GatedStream(httpx.AsyncByteStream):
        async def __aiter__(self):
            yield _event({"content": '{"summary":"第一段'})
            waiting.set()
            assert await asyncio.to_thread(release.wait, 8)
            rest = dict(summary_segment_ids=[0], primary_domain="测试", secondary_topics=[],
                        content_format="演示", key_claims=[], explicitly_stated_preferences=[],
                        topic_evidence=[], cross_checks=[], edit_suggestions=[],
                        propagation=dict(thesis="合成内容", mechanisms=[], reuse="无", tradeoff="无",
                                         unassessed=["hook", "retention", "payoff", "interaction"]))
            yield _event({"content": '摘要",' + json.dumps(rest)[1:]}, "stop")
            yield b"data: [DONE]\n\n"

    def respond(request):
        assert "合成字幕" in json.loads(request.content)["messages"][1]["content"]
        return httpx.Response(200, headers={"content-type": "text/event-stream"}, stream=GatedStream())
    monkeypatch.setattr(LocalInsightGenerator, "_client",
        lambda self, timeout: httpx.AsyncClient(transport=httpx.MockTransport(respond)))
    token = "test_fixture_isolated_progress"
    app = create_app(tmp_path / "app", token)
    with TestClient(app, headers={"X-Analyst-Token": token}) as client:
        saved = client.post("/api/settings", json=dict(model_provider="local", LOCAL_MODEL="test_fixture",
                                                       performance_mode="low_memory", asr_mode="local"))
        assert saved.status_code == 200
        task = client.post("/api/local-videos", json={"path": str(path)}).json()
        url = "/api/tasks/" + task["id"]
        try:
            assert waiting.wait(6)
            preview = client.get(url + "/progress").json()
            assert client.get(url).json()["status"] == "running"
            assert [e["text"] for e in preview["events"] if e["kind"] in ("embedded", "model")] == [
                "合成字幕", "第一段"]
            with app.state.session_factory() as db:
                assert db.query(VideoAnalysis).count() == 0
        finally:
            release.set()
        for _ in range(100):
            state = client.get(url).json()
            if state["status"] != "running":
                break
            time.sleep(0.02)
        assert state["status"] == "completed"
        final = client.get(url + "/progress", params={"after": preview["cursor"]}).json()
        assert any(e["kind"] == "summary" and e["text"] == "第一段摘要" for e in final["events"])
        with app.state.session_factory() as db:
            row = db.query(VideoAnalysis).one()
            assert row.result["provenance"] == "test_fixture"
            assert row.result["summary_evidence"][0]["source_kind"] == "embedded"
            assert_analysis_integrity(db, row)
