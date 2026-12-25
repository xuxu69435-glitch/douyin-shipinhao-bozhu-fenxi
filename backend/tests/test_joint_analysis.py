"""Real synthetic media; model answers are explicit fixtures, never live usage."""

import asyncio
import json
from pathlib import Path
import subprocess
from types import SimpleNamespace

from fastapi.testclient import TestClient
import httpx
import pytest
from sqlalchemy import select

from app.evidence import assert_analysis_integrity, assert_report_integrity, segments_for_version
from app.frame_sampling import sample_video
from app.insights import OpenAICompatibleInsightGenerator, validate_visual_observations, EvidenceIntegrityError
from app.main import create_app
from app.media import subprocess_options
from app.models import VideoAnalysis, VideoRecord, TranscriptSegment, TaskRecord, TaskVideoRecord
from app.pipeline import analyze_media
from app.reporting import build_creator_report, export_report_markdown
from app.transcription import AsrResult, AsrSegment


def draft(frame_id):
    return {"summary": "合成测试画面", "summary_segment_ids": [frame_id], "primary_domain": "测试",
        "secondary_topics": [], "content_format": "合成视频", "key_claims": [],
        "explicitly_stated_preferences": [], "discussed_entities": [],
        "visual_observations": [{"category": "composition", "text": "合成蓝色画面", "segment_ids": [frame_id]}]}


def media(path, dynamic=False):
    video = "testsrc2=size=160x120:rate=12:duration=4" if dynamic else "color=c=blue:s=160x120:r=12:d=4"
    subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-f", "lavfi", "-i", video,
        "-f", "lavfi", "-i", "sine=frequency=440:duration=4", "-c:v", "mpeg4", "-c:a", "aac", str(path)],
        check=True, capture_output=True, **subprocess_options())


def test_speaking_video_always_has_frames_preserves_original_subtitles_and_cache(tmp_path, monkeypatch):
    source = tmp_path / "speaking.mp4"; media(source)
    token = "fixture-joint-test-token-123456789"
    app = create_app(tmp_path / "data", token)
    factory = app.state.session_factory
    class ASR:
        model_version = "fixture-asr"
        calls = 0
        def transcribe(self, _):
            self.calls += 1
            return AsrResult(self.model_version, (AsrSegment(0, 100, 1800, "真实合成字幕入口"),))
    class Vision:
        supports_visual = True
        model = cache_identity = "fixture-vision"
        calls = 0
        last_run = {}
        async def generate_visual(self, materials):
            self.calls += 1
            assert {x.source_kind for x in materials} == {"asr", "frame", "caption"}
            self.last_run = {"requests": 1, "provider": "test_fixture"}
            return draft(next(x.segment_id for x in materials if x.source_kind == "frame"))
    asr = ASR(); vision = Vision()
    kwargs = dict(file_path=source, factory=factory, scratch_dir=tmp_path / "scratch", platform="test_fixture",
        platform_video_id="joint-fixture", author_platform_id="fixture", title="平台原文案",
        source_url="fixture://joint", transcriber=asr, generator=vision, provenance="test_fixture")
    result = asyncio.run(analyze_media(**kwargs))
    with factory() as session:
        analysis = session.scalar(select(VideoAnalysis))
        assert analysis.result["analysis_basis"] == "multimodal"
        assert analysis.result["sampling"]["base_fps"] == 1
        assert analysis.result["sampling"]["base_max_gap_ms"] <= 1000
        assert analysis.result["has_effective_speech"]
        original = list(session.scalars(select(TranscriptSegment)))
        assert len(original) == 1 and original[0].text == "真实合成字幕入口"
        assert original[0].transcript_version == analysis.result["source_transcript_version"]
        assert_analysis_integrity(session, analysis)
    async def forbidden(*args, **kwargs):
        pytest.fail("Successful joint cache must not decode frames again")
    monkeypatch.setattr("app.frame_sampling.sample_video", forbidden)
    repeat = asyncio.run(analyze_media(**kwargs))
    assert repeat.reused_analysis and asr.calls == vision.calls == 1
    with factory.begin() as session:
        task = TaskRecord(platform="test_fixture", input_text="fixture", source_url="fixture://profile", source_kind="profile",
            max_videos=10, status="completed", stop_reason="end_of_list")
        session.add(task); session.flush()
        session.add(TaskVideoRecord(task_id=task.id, video_id=result.video_id, phase="analysis", status="completed"))
        session.flush(); report = build_creator_report(session, task.id)
        assert report.result["sample"]["multimodal_analyzed_count"] == 1
        assert report.result["sample"]["no_speech_total_count"] == 0
        assert report.result["visual_observations"]
        assert_report_integrity(session, report.result)
        assert "画面与制作观察" in export_report_markdown(report.result)
        broken = json.loads(json.dumps(report.result))
        reference = broken["visual_observations"][0]["evidence"][0]
        reference["analysis_version"] = "missing-analysis-fixture"
        with pytest.raises(ValueError, match="分析版本"):
            assert_report_integrity(session, broken)
        session.add(VideoAnalysis(video_id=result.video_id, analysis_version="different-analysis-fixture",
            transcript_version="different-material-fixture", model_id="fixture-vision", result={}))
        session.flush()
        reference["analysis_version"] = "different-analysis-fixture"
        with pytest.raises(ValueError, match="材料版本"):
            assert_report_integrity(session, broken)
    with TestClient(app) as client:
        response = client.get(f"/api/videos/{result.video_id}/subtitles/{result.transcript_version}/srt",
                              headers={"X-Analyst-Token": token})
        assert response.status_code == 200
        assert "真实合成字幕入口" in response.json()["content"]
        assert "平台原文案" not in response.json()["content"]
    with factory.begin() as session:
        copied = next(x for x in segments_for_version(session, result.video_id, result.transcript_version) if x.source_kind == "asr")
        copied.text = "changed"
        with pytest.raises(ValueError, match="原始ASR"):
            assert_analysis_integrity(session, session.scalar(select(VideoAnalysis)))


def test_scene_transition_and_dense_motion_use_actual_time_index(tmp_path):
    source = tmp_path / "cut.mp4"
    subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-f", "lavfi", "-i",
        "color=c=blue:s=160x120:r=12:d=2", "-f", "lavfi", "-i", "color=c=red:s=160x120:r=12:d=2",
        "-filter_complex", "[0:v][1:v]concat=n=2:v=1:a=0", "-c:v", "mpeg4", str(source)],
        check=True, capture_output=True, **subprocess_options())
    frames, coverage = asyncio.run(sample_video(source, tmp_path / "frames", 4))
    assert coverage["scene_candidates"] >= 1
    assert all(t in {row["start_ms"] for row in frames} for t in (0, 1000, 2000, 3000))
    assert any("候选前后帧" in row["text"] and row["start_ms"] < 2000 for row in frames)
    moving = tmp_path / "moving.mp4"; media(moving, dynamic=True)
    frames, coverage = asyncio.run(sample_video(moving, tmp_path / "moving-frames", 4))
    assert coverage["dense_windows"] >= 1
    dense = [SimpleNamespace(**row) for row in frames if "连续帧窗口" in row["text"]]
    for index, item in enumerate(dense): item.segment_id = index
    validate_visual_observations({"visual_observations": [{"category": "camera_movement", "segment_ids": [0, 1, 2]}]}, dense)
    for item in dense: item.text = "每秒基础帧"
    with pytest.raises(EvidenceIntegrityError, match="连续窗口"):
        validate_visual_observations({"visual_observations": [{"category": "camera_movement", "segment_ids": [0, 1, 2]}]}, dense)


def test_joint_pause_is_interrupted_and_resume_reuses_asr_and_frames(tmp_path, monkeypatch):
    from app.models import AnalysisRun
    from app.worker import TaskPaused
    source = tmp_path / "pause.mp4"; media(source)
    app = create_app(tmp_path / "data", "fixture-pause-joint-token-123456789")
    factory = app.state.session_factory
    class ASR:
        model_version = "fixture-asr"
        calls = 0
        def transcribe(self, _):
            self.calls += 1
            return AsrResult(self.model_version, (AsrSegment(0, 0, 1000, "fixture ASR"),))
    class Vision:
        model = cache_identity = "fixture-pause"
        supports_visual = True
        paused = True
        last_run = {}
        async def generate_visual(self, materials):
            if self.paused: raise TaskPaused()
            return draft(next(item.segment_id for item in materials if item.asset_path))
    asr = ASR(); vision = Vision()
    kwargs = dict(file_path=source, factory=factory, scratch_dir=tmp_path / "scratch", platform="test_fixture",
        platform_video_id="paused", author_platform_id="fixture", title="fixture caption", source_url="fixture://pause",
        transcriber=asr, generator=vision, provenance="test_fixture")
    with pytest.raises(TaskPaused): asyncio.run(analyze_media(**kwargs))
    with factory() as session:
        assert session.scalar(select(AnalysisRun)).status == "interrupted"
        assert session.scalar(select(VideoRecord)).processing_status == "materials_ready"
        assert len(list(session.scalars(select(TranscriptSegment)))) == 1
    async def no_decode(*args, **kwargs): pytest.fail("Saved frame index must be reused")
    monkeypatch.setattr("app.frame_sampling.sample_video", no_decode)
    vision.paused = False
    result = asyncio.run(analyze_media(**kwargs))
    assert result.status == "analyzed" and result.reused_transcript and asr.calls == 1


def test_sampling_pause_kills_owned_ffmpeg_and_only_cleans_its_temporary_directory(tmp_path, monkeypatch):
    source = tmp_path / "moving.mp4"; media(source, dynamic=True)
    from app.worker import TaskPaused
    import app.frame_sampling as sampling
    original = sampling.subprocess.Popen; processes = []
    def start(*args, **kwargs):
        process = original(*args, **kwargs); processes.append(process); return process
    monkeypatch.setattr(sampling.subprocess, "Popen", start)
    keep = tmp_path / "frames"; keep.mkdir(); (keep / "previous.jpg").write_bytes(b"keep")
    async def paused(): raise TaskPaused()
    with pytest.raises(TaskPaused):
        asyncio.run(sample_video(source, keep, 4, paused))
    assert processes and all(p.poll() is not None for p in processes)
    assert (keep / "previous.jpg").read_bytes() == b"keep"
    assert not list(keep.glob("frame-index-*"))
    with pytest.raises(ValueError, match="30分钟"):
        asyncio.run(sample_video(source, keep, 1801))


def test_joint_requests_batch_temporally_and_merge_only_validated_ids(tmp_path, monkeypatch):
    asset = tmp_path / "fixture.jpg"; asset.write_bytes(b"explicit fake JPEG for HTTP fixture")
    materials = [SimpleNamespace(segment_id=i, source_kind="frame", start_ms=i*1000, end_ms=None,
        text="每秒基础帧", asset_path=str(asset)) for i in range(401)]
    materials.append(SimpleNamespace(segment_id=500, source_kind="asr", start_ms=398000, end_ms=400900,
        text="跨边界语音", asset_path=None))
    captured = []
    def response(request):
        body = json.loads(request.content); content = body["messages"][1]["content"]
        captured.append(content)
        if isinstance(content, list):
            ids = [json.loads(item["text"])["segment_id"] for item in content
                   if item["type"] == "text" and item["text"].startswith('{')]
            chosen = next(key for key in ids if key != 500)
        else:
            chosen = 0
        return httpx.Response(200, json={"choices": [{"message": {"content": json.dumps(draft(chosen))}, "finish_reason": "stop"}],
            "usage": {"prompt_tokens": 20, "completion_tokens": 5, "prompt_tokens_details": {"cached_tokens": 3}}})
    original = httpx.AsyncClient
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kw: original(transport=httpx.MockTransport(response), **kw))
    generator = OpenAICompatibleInsightGenerator("https://fixture.invalid/v1", "fixture-key", "fixture-vision")
    result = asyncio.run(generator.generate_visual(materials))
    assert generator.last_run["requests"] == 3 and generator.last_run["chunks"] == 2
    assert generator.last_run["cached_prompt_tokens"] == 9
    assert generator.last_run["unreported_requests"] == 0
    assert result["visual_observations"] and isinstance(captured[-1], str)
    assert all(any('跨边界语音' in item.get("text", "") for item in chunk) for chunk in captured[:2])
    generator.MAX_CHUNKS = 1
    with pytest.raises(ValueError, match="5个分段"):
        asyncio.run(generator.generate_visual(materials))
    assert generator.last_run["requests"] == 0


def test_duplicate_frames_keep_ids_and_high_detail(tmp_path,monkeypatch):
    path = tmp_path / "asset.jpg"
    path.write_bytes(b"test_fixture")
    materials = [SimpleNamespace(segment_id=i,source_kind="frame",start_ms=i*1000,end_ms=None,
        text="每秒基础帧" if i<2 else "镜头变化",asset_sha256="same",asset_path=str(path)) for i in range(3)]
    generator = OpenAICompatibleInsightGenerator("https://fixture.invalid/v1","fixture","fixture")
    async def request(client,content,allowed):
        assert allowed == {0,1,2}
        assert [z["image_url"]["detail"] for z in content if z["type"]=="image_url"] == ["low","high"]
        desc = [json.loads(z["text"]) for z in content[1:] if z["type"]=="text"]
        assert desc[1]["same_frame_as"] == 0 and desc[1]["start_ms"] == 1000
        return draft(1)
    monkeypatch.setattr(generator,"_request",request)
    asyncio.run(generator.generate_visual(materials))
    assert generator.last_run["sent_images"] == 2


def test_invalid_camera_citation_is_corrected_once_with_original_images(tmp_path, monkeypatch):
    asset = tmp_path / "fixture.jpg"; asset.write_bytes(b"fixture")
    item = SimpleNamespace(segment_id=1, source_kind="frame", start_ms=0, end_ms=None,
                           text="每秒基础帧", asset_path=str(asset))
    attempts = []
    def respond(request):
        body = json.loads(request.content); attempts.append(body)
        result = draft(1)
        if len(attempts) == 1: result["visual_observations"][0]["category"] = "camera_movement"
        return httpx.Response(200, json={"choices": [{"message": {"content": json.dumps(result)}}]})
    original = httpx.AsyncClient
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kw: original(transport=httpx.MockTransport(respond), **kw))
    generator = OpenAICompatibleInsightGenerator("https://fixture.invalid/v1", "fixture-key", "fixture")
    result = asyncio.run(generator.generate_visual([item]))
    assert result["visual_observations"][0]["category"] == "composition"
    assert generator.last_run["validation_retries"] == 1 and generator.last_run["requests"] == 2
    assert generator.last_run["unreported_requests"] == 2
    assert attempts[0]["messages"][1] == attempts[1]["messages"][1]


def test_overlong_video_is_rejected_before_asr_or_frame_processing(tmp_path, monkeypatch):
    source = tmp_path / "fixture.mp4"; source.write_bytes(b"test_fixture probe metadata")
    monkeypatch.setattr("app.pipeline.probe_media", lambda _: {"format": {"duration": "1801"}})
    async def forbidden(*args, **kwargs): pytest.fail("No frames should be processed")
    monkeypatch.setattr("app.frame_sampling.sample_video", forbidden)
    app = create_app(tmp_path / "data", "fixture-duration-limit-token-123456789")
    with pytest.raises(ValueError, match="未开始转写"):
        asyncio.run(analyze_media(file_path=source, factory=app.state.session_factory, scratch_dir=tmp_path / "scratch",
            platform="test_fixture", platform_video_id="overlong", author_platform_id="fixture", title="fixture",
            source_url="fixture://overlong", transcriber=None, generator=SimpleNamespace(supports_visual=True)))
