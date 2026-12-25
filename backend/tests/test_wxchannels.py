"""Synthetic REST/page/media fixtures; never real WeChat or paid model proof."""

import hashlib
import sqlite3
import subprocess
import time
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.database import build_session_factory
from app.job_processor import LiveTaskProcessor
from app.main import create_app
from app.media import InvalidMedia, subprocess_options
from app.models import CreatorProfile, TaskRecord, VideoRecord
from app.platform_links import parse_channels_input, parse_platform_input
from app.runtime_settings import RuntimeSettings
from app.transcription import AsrResult, AsrSegment
from app.worker import PrerequisiteMissing, TaskPaused
from app.wxchannels_collector import WxChannelsCollector


AUTHOR = "v2_fixture@finder"
WORK = "18446744073709551615"
SHARE = "https://weixin.qq.com/sph/Demo0008xx"
PROFILE = "https://channels.weixin.qq.com/web/pages/profile?username=v2_fixture%40finder"


def item(work=WORK, author=AUTHOR):
    return {"id": work, "objectNonceId": "nonce-for-fixture", "createtime": 1700000000,
        "contact": {"username": author, "nickname": "合成视频号作者"},
        "objectDesc": {"description": "仅测试用文案", "mediaType": 4,
            "media": [{"url": "https://finder.video.qq.com/fixture.mp4?token=", "urlToken": "private-fixture",
                       "decodeKey": "12345"}]}}


def ok(data):
    return httpx.Response(200, json={"code": 0, "data": {"errCode": 0, "data": data}})


@pytest.mark.parametrize("text,kind", [(SHARE, "video"), ("复制 " + SHARE + "。", "video"),
    (PROFILE, "profile"), ("https://channels.weixin.qq.com/web/pages/feed?oid=123&nid=456", "video"),
    ("https://channels.weixin.qq.com/web/pages/feed?eid=encrypted", "video"),
    ("https://channels.weixin.qq.com/finder-preview/pages/sph?id=Demo0008xx", "video")])
def test_channels_links(text, kind):
    target = parse_platform_input(text)
    assert target.platform == "wxchannels" and target.kind == kind


@pytest.mark.parametrize("text", ["https://weixin.qq.com.evil.example/sph/abc", "http://weixin.qq.com/sph/abc",
    "https://x:y@weixin.qq.com/sph/abc", "https://weixin.qq.com:9999/sph/abc", "wxid_fixture",
    "https://channels.weixin.qq.com/web/pages/profile?username=昵称", "https://channels.weixin.qq.com/web/pages/feed",
    "https://127.0.0.1/sph/abc", "https://weixin.qq.com/sph/abc/../bad"])
def test_channels_reject_unsafe_or_unverified_links(text):
    with pytest.raises(ValueError):
        parse_channels_input(text)


@pytest.mark.parametrize("value", ["https://example.com", "http://localhost:2022", "http://127.0.0.2:2022",
    "http://127.0.0.1:2022/api", "http://user:pass@127.0.0.1:2022", "http://127.0.0.1:2022?x=1"])
def test_settings_service_is_strictly_loopback(value):
    with pytest.raises(ValueError):
        RuntimeSettings(wxchannels_api_url=value)
    assert RuntimeSettings(wxchannels_api_url="http://[::1]:2022/").wxchannels_api_url == "http://[::1]:2022"


@pytest.mark.asyncio
async def test_real_protocol_shapes_precision_dedup_and_page_two():
    calls = []
    def respond(request):
        calls.append((request.url.path, dict(request.url.params)))
        if request.url.path.endswith("/status"):
            return ok({"available": True})
        if request.url.path.endswith("/profile"):
            return ok({"object": item(request.url.params.get("oid", WORK))})
        marker = request.url.params["next_marker"]
        return ok({"object": [item(), item()] if not marker else [item(), item("2")],
            "continueFlag": 1 if not marker else 0, "lastBuffer": "opaque +/=cursor" if not marker else ""})
    collector = WxChannelsCollector("http://127.0.0.1:2022", transport=httpx.MockTransport(respond))
    video = await collector.video_detail(SHARE)
    assert video.platform_video_id == WORK and video.author_platform_id == AUTHOR
    assert video.author_name == "合成视频号作者"
    assert video.source_url == SHARE and "private-fixture" not in repr(video)
    works = await collector.author_works(AUTHOR, 10)
    assert [v.platform_video_id for v in works.videos] == [WORK, "2"]
    assert works.pages_fetched == 2 and works.second_page_new_ids == 1 and works.stop_reason == "end_of_list"
    assert calls[-1][1]["next_marker"] == "opaque +/=cursor"
    await collector.video_detail("https://channels.weixin.qq.com/web/pages/feed?oid=123&nid=456")
    assert calls[-1][1] == {"oid": "123", "nid": "456"}


@pytest.mark.asyncio
async def test_page_cap_no_extra_request_and_repeated_cursor():
    count = 0
    def respond(request):
        nonlocal count
        if request.url.path.endswith("/status"):
            return ok({"available": True})
        count += 1
        return ok({"object": [item(str(i)) for i in range(12)] if count == 1 else [item("20")],
            "continueFlag": 1, "lastBuffer": "same"})
    collector = WxChannelsCollector("http://127.0.0.1:2022", transport=httpx.MockTransport(respond))
    works = await collector.author_works(AUTHOR, 10)
    assert len(works.videos) == 10 and count == 1 and works.stop_reason == "requested_limit"
    count = 0
    works = await collector.author_works(AUTHOR, 30)
    assert count == 2 and len(works.videos) == 13 and works.stop_reason == "repeated_cursor"


@pytest.mark.asyncio
@pytest.mark.parametrize("payload", [{"code": 400, "msg": "private-url-or-cookie"},
    {"code": 0, "data": {"errCode": 403, "errMsg": "secret", "data": {"object": item()}}},
    {"code": 0, "data": {"errCode": 0, "data": {"BaseResponse": {"Ret": 1}}}}])
async def test_rejected_envelopes_cannot_be_misreported_as_success(payload):
    collector = WxChannelsCollector("http://127.0.0.1:2022", transport=httpx.MockTransport(lambda _: httpx.Response(200, json=payload)))
    with pytest.raises(PrerequisiteMissing) as error:
        await collector.video_detail(SHARE)
    assert "secret" not in str(error.value) and "private-url" not in str(error.value)


@pytest.mark.asyncio
async def test_disconnected_page_and_cross_author_stop():
    collector = WxChannelsCollector("http://127.0.0.1:2022", transport=httpx.MockTransport(lambda _: ok({"available": False})))
    with pytest.raises(PrerequisiteMissing, match="页面尚未连接"):
        await collector.video_detail(SHARE)
    def respond(request):
        return ok({"available": True}) if request.url.path.endswith("/status") else ok({
            "object": [item(author="another@finder")], "continueFlag": 0})
    collector.transport = httpx.MockTransport(respond)
    with pytest.raises(ValueError, match="不同作者"):
        await collector.author_works(AUTHOR, 10)
    collector.transport = httpx.MockTransport(lambda request: ok({"available": True})
        if request.url.path.endswith("/status") else ok({"object": item()}))
    with pytest.raises(ValueError, match="作品ID不一致"):
        await collector.video_detail("https://channels.weixin.qq.com/web/pages/feed?oid=123&nid=456")


@pytest.mark.parametrize("change", ["id", "author", "media", "image"])
def test_invalid_work_never_enters_evidence(change):
    obj = item()
    if change == "id": obj["id"] = float(WORK)
    if change == "author": obj["contact"]["username"] = "display-name"
    if change == "media": obj["objectDesc"]["media"][0]["url"] = "http://127.0.0.1/secret"
    if change == "image": obj["objectDesc"]["mediaType"] = 2
    with pytest.raises((ValueError, PrerequisiteMissing)):
        WxChannelsCollector("http://127.0.0.1:2022").candidate(obj)


@pytest.fixture
def clip(tmp_path):
    path = tmp_path / "fixture.mp4"
    subprocess.run(["ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error", "-y", "-f", "lavfi", "-i",
        "color=c=blue:s=128x96:r=4:d=1", "-f", "lavfi", "-i", "sine=frequency=800:duration=1",
        "-c:v", "mpeg4", "-c:a", "aac", "-shortest", str(path)],
        check=True, capture_output=True, **subprocess_options())
    return path.read_bytes()


@pytest.mark.asyncio
async def test_verified_play_download_atomic_pause_redirect_and_size(tmp_path, clip):
    calls = []
    def respond(request):
        calls.append(request)
        assert request.url.path == "/play" and request.url.params["key"] == "12345"
        return httpx.Response(200, content=clip)
    collector = WxChannelsCollector("http://127.0.0.1:2022", transport=httpx.MockTransport(respond))
    candidate = collector.candidate(item())
    destination = tmp_path / "download.mp4"
    result = await collector.download(candidate.media_url, destination)
    assert result["sha256"] == hashlib.sha256(clip).hexdigest() and destination.read_bytes() == clip
    async def pause(): raise TaskPaused()
    with pytest.raises(TaskPaused):
        await collector.download(candidate.media_url, destination, checkpoint=pause)
    assert destination.read_bytes() == clip and not destination.with_suffix(".part").exists()
    with pytest.raises(InvalidMedia, match="200MB"):
        await collector.download(candidate.media_url, destination, max_bytes=1)
    collector.transport = httpx.MockTransport(lambda _: httpx.Response(302, headers={"location": "http://127.0.0.1:1/secret"}))
    with pytest.raises(InvalidMedia): await collector.download(candidate.media_url, destination)
    with pytest.raises(InvalidMedia): await collector.download("http://127.0.0.1:2022/arbitrary", destination)
    assert destination.read_bytes() == clip


def test_migrate_012_task_platform_preserves_rows_and_is_idempotent(tmp_path):
    factory, engine = build_session_factory(tmp_path)
    with factory.begin() as session:
        session.add_all([TaskRecord(id="old", input_text="x", source_url="x", source_kind="video", max_videos=1, status="failed", error_message="preserve"),
            TaskRecord(id="local", input_text="x", source_url="x", source_kind="local", max_videos=1, status="completed")])
    engine.dispose()
    with sqlite3.connect(tmp_path / "analyst.sqlite3") as connection:
        connection.execute("ALTER TABLE tasks DROP COLUMN platform")
        before = connection.execute("SELECT id,status,error_message,created_at FROM tasks ORDER BY id").fetchall()
    for _ in range(2):
        factory, engine = build_session_factory(tmp_path)
        with factory() as session:
            assert session.get(TaskRecord, "old").platform == "douyin"
            assert session.get(TaskRecord, "local").platform == "local"
        engine.dispose()
    with sqlite3.connect(tmp_path / "analyst.sqlite3") as connection:
        assert connection.execute("SELECT id,status,error_message,created_at FROM tasks ORDER BY id").fetchall() == before


def test_disabled_channels_and_model_free_diagnostics(tmp_path, monkeypatch):
    app = create_app(tmp_path, "fixture-wxchannels-token-123456")
    headers = {"X-Analyst-Token": "fixture-wxchannels-token-123456"}
    def unavailable(request): raise httpx.ConnectError("fixture unavailable", request=request)
    collector = WxChannelsCollector("http://127.0.0.1:2022", transport=httpx.MockTransport(unavailable))
    monkeypatch.setattr("app.wxchannels_api.WxChannelsCollector", lambda _: collector)
    with TestClient(app) as client:
        assert client.get("/api/wxchannels/status").status_code == 401
        assert client.get("/api/wxchannels/status", headers=headers).json()["connected"] is False
        probe = client.post("/api/diagnostics/wxchannels", headers=headers, json={"input_text": SHARE}).json()
        assert not probe["complete"] and not probe["model_called"] and probe["steps"][-1]["name"] == "service"
        assert "private" not in client.get("/api/diagnostics/wxchannels/export", headers=headers).text
        task = client.post("/api/tasks", headers=headers, json={"input_text": SHARE}).json()
        for _ in range(100):
            state = client.get("/api/tasks/" + task["id"], headers=headers).json()
            if state["status"] == "blocked": break
            time.sleep(0.02)
        assert state["platform"] == "wxchannels" and state["error_code"] == "WXCHANNELS_DISABLED"


def test_channels_worker_joint_analysis_reports_and_reuses_saved_media(tmp_path, clip):
    class ASR:
        model_version = "fixture-asr"
        def transcribe(self, _): return AsrResult(self.model_version, (AsrSegment(0, 0, 800, "合成字幕"),))
    class Model:
        supports_visual = True
        model = "fixture-visual"
        cache_identity = "fixture-joint-wx"
        last_run = {"requests": 0}
        calls = 0
        async def generate_visual(self, materials, checkpoint=None):
            self.calls += 1
            assert {"asr", "caption", "frame"} <= {m.source_kind for m in materials}
            return {"summary": "合成联合分析", "summary_segment_ids": [m.segment_id for m in materials][:3],
                "primary_domain": "测试", "secondary_topics": [], "content_format": "合成",
                "key_claims": [], "explicitly_stated_preferences": [], "discussed_entities": [], "visual_observations": []}
    downloads = []
    def respond(request):
        if request.url.path.endswith("/status"): return ok({"available": True})
        if request.url.path == "/play":
            downloads.append(str(request.url)); return httpx.Response(200, content=clip)
        return ok({"object": [item(), item("2")], "continueFlag": 0})
    app = create_app(tmp_path, "fixture-wxchannels-token-123456")
    model = Model()
    app.state.worker.processor = LiveTaskProcessor(app.state.session_factory, tmp_path,
        WxChannelsCollector("http://127.0.0.1:2022", transport=httpx.MockTransport(respond)),
        ASR(), model, provenance="test_fixture", platform="wxchannels")
    headers = {"X-Analyst-Token": "fixture-wxchannels-token-123456"}
    with TestClient(app) as client:
        for iteration in range(2):
            task = client.post("/api/tasks", headers=headers, json={"input_text": PROFILE}).json()
            for _ in range(250):
                state = client.get("/api/tasks/" + task["id"], headers=headers).json()
                if state["status"] in {"completed", "failed", "blocked"}: break
                time.sleep(0.02)
            assert state["status"] == "completed", state
            assert state["success_count"] == 2 and state["creator_name"] == "合成视频号作者"
            reports = client.get(f"/api/tasks/{task['id']}/reports", headers=headers).json()
            report = client.get(f"/api/reports/{reports[0]['id']}", headers=headers).json()
            assert report["provenance"] == "test_fixture" and report["sample"]["analyzed_count"] == 2
        assert len(downloads) == 2 and model.calls == 2
        with app.state.session_factory() as session:
            assert session.get(CreatorProfile, ("wxchannels", AUTHOR)).display_name == "合成视频号作者"
            videos = list(session.scalars(select(VideoRecord)))
            assert len(videos) == 2 and all(v.platform == "wxchannels" for v in videos)
            assert all(Path(v.media_path).is_relative_to(tmp_path / "media" / "wxchannels") for v in videos)
            assert all("private-fixture" not in v.source_url for v in videos)
