"""M1/M2 job integration with TEST-ONLY provider/ASR/LLM, never live Douyin."""

import asyncio
import subprocess
import time

from fastapi.testclient import TestClient
from sqlalchemy import select

from app.collector import AuthorWorks, VideoCandidate
from app.job_processor import LiveTaskProcessor, safe_error
from app.main import create_app
from app.models import CreatorReport, TaskVideoRecord, TranscriptSegment, VideoAnalysis
from app.transcription import AsrResult, AsrSegment

AUTHOR = "creatorTEST123"


class ProviderFixture:
    def __init__(self, missing_one=False):
        self.missing_one = missing_one

    async def profile_id(self, _url):
        return AUTHOR

    async def video_detail(self, _url):
        return self._videos()[0]

    def _videos(self):
        return [VideoCandidate(f"700000000000000000{i}", AUTHOR, f"测试作品{i}", None,
                               f"https://www.douyin.com/video/700000000000000000{i}",
                               None if self.missing_one and i == 0 else "https://www.douyinvod.com/public-test.mp4",
                               author_name="合成博主")
                for i in range(2)]

    async def author_works(self, _author_id, _max_videos):
        return AuthorWorks(AUTHOR, self._videos(), 2, "end_of_list", 1, self._videos()[1])


class ASRFixture:
    model_version = "test-only-asr"

    def transcribe(self, _audio):
        return AsrResult(self.model_version, (AsrSegment(0, 100, 1500, "我介绍人工智能工具。"),))


class LLMFixture:
    model = "test-only-llm"

    async def generate(self, _segments):
        return {
            "summary": "介绍人工智能工具", "summary_segment_ids": [0],
            "primary_domain": "人工智能", "secondary_topics": ["AI工具"],
            "content_format": "解说", "key_claims": [],
            "explicitly_stated_preferences": [], "discussed_entities": [],
        }


async def fake_media_download(_url, destination):
    destination.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run([
        "ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error", "-y",
        "-f", "lavfi", "-i", "color=c=black:s=128x96:r=4:d=2",
        "-f", "lavfi", "-i", "sine=frequency=800:sample_rate=16000:duration=2",
        "-c:v", "mpeg4", "-c:a", "aac", "-shortest", str(destination),
    ], capture_output=True, check=True, timeout=30)
    return {"size_bytes": destination.stat().st_size}


def until_done(client, headers, task_id):
    for _ in range(250):
        task = client.get(f"/api/tasks/{task_id}", headers=headers).json()
        if task["status"] in {"completed", "failed", "blocked"}:
            return task
        time.sleep(0.02)
    raise AssertionError(task)


def test_plan_rate_limit_blocks_batch_and_resumes_with_saved_joint_materials(tmp_path):
    class RateError(RuntimeError):
        code = "rate_limited"
    class Limited(LLMFixture):
        supports_visual = True
        cache_identity = "fixture-joint-rate-limit"
        last_run = {}
        limited = True
        async def generate_visual(self, materials, checkpoint=None):
            self.last_run = {"requests": 1, "provider": "test_fixture"}
            if self.limited:
                raise RateError("test_fixture quota")
            result = await super().generate([])
            result["summary_segment_ids"] = [next(x.segment_id for x in materials if x.source_kind == "frame")]
            return result
    token = "test-joint-rate-limit-1234567890"
    headers = {"X-Analyst-Token": token}
    app = create_app(tmp_path, token)
    model = Limited()
    app.state.worker.processor = LiveTaskProcessor(app.state.session_factory, tmp_path, ProviderFixture(),
        ASRFixture(), model, fake_media_download, provenance="test_fixture")
    with TestClient(app) as client:
        task = client.post("/api/tasks", headers=headers,
            json={"input_text": f"https://www.douyin.com/user/{AUTHOR}"}).json()
        state = until_done(client, headers, task["id"])
        assert state["status"] == "blocked" and state["error_code"] == "MODEL_RATE_LIMITED"
        with app.state.session_factory() as session:
            assert len(list(session.scalars(select(TaskVideoRecord)))) == 1
            assert len(list(session.scalars(select(TranscriptSegment)))) == 1
        assert list((tmp_path / "visual").glob("*/*-coverage.json"))
        model.limited = False
        assert client.post(f"/api/tasks/{task['id']}/resume", headers=headers).status_code == 200
        state = until_done(client, headers, task["id"])
        assert state["status"] == "completed" and state["success_count"] == 2


def test_profile_task_completes_real_ffmpeg_but_mocked_models(tmp_path):
    token = "test-xxxxxxx-yyyyyyyyy-zzzzzzz"
    headers = {"X-Analyst-Token": token}
    app = create_app(tmp_path, token)
    app.state.worker.processor = LiveTaskProcessor(
        app.state.session_factory, tmp_path, ProviderFixture(), ASRFixture(),
        LLMFixture(), fake_media_download, provenance="test_fixture",
    )
    with TestClient(app) as client:
        task = client.post("/api/tasks", headers=headers,
                           json={"input_text": f"https://www.douyin.com/user/{AUTHOR}", "max_videos": 10}).json()
        state = until_done(client, headers, task["id"])
        assert state["status"] == "completed"
        assert state["success_count"] == 2 and state["failure_count"] == 0
        assert state["stop_reason"] == "end_of_list"
        assert state["creator_name"] == "合成博主"
        assert client.get('/api/tasks', headers=headers).json()[0]['creator_name'] == '合成博主'
        linked = client.get(f"/api/tasks/{task['id']}/videos", headers=headers).json()
        assert len(linked) == 2
        reports = client.get(f"/api/tasks/{task['id']}/reports", headers=headers).json()
        assert len(reports) == 1
        report = client.get(f"/api/reports/{reports[0]['id']}", headers=headers).json()
        assert report["provenance"] == "test_fixture"
        assert report["sample"]["analyzed_count"] == 2
        assert report["main_directions"][0]["percentage"] == 100.0
        with app.state.session_factory() as session:
            assert len(session.scalars(select(TranscriptSegment)).all()) == 2
            assert len(session.scalars(select(VideoAnalysis)).all()) == 2
            assert len(session.scalars(select(CreatorReport)).all()) == 1


def test_partial_failure_still_builds_honest_sample_report(tmp_path):
    token = "test-xxxxxxx-yyyyyyyyy-zzzzzzz"
    headers = {"X-Analyst-Token": token}
    app = create_app(tmp_path, token)
    app.state.worker.processor = LiveTaskProcessor(
        app.state.session_factory, tmp_path, ProviderFixture(missing_one=True),
        ASRFixture(), LLMFixture(), fake_media_download, provenance="test_fixture",
    )
    with TestClient(app) as client:
        task = client.post("/api/tasks", headers=headers,
                           json={"input_text": f"https://www.douyin.com/user/{AUTHOR}"}).json()
        done = until_done(client, headers, task["id"])
        assert done["status"] == "completed"
        assert done["success_count"] == 1 and done["failure_count"] == 1
        with app.state.session_factory() as session:
            failed = session.scalar(select(TaskVideoRecord).where(TaskVideoRecord.status == "failed"))
            assert "媒体地址" in failed.error_message
        report_meta = client.get(f"/api/tasks/{task['id']}/reports", headers=headers).json()[0]
        report = client.get(f"/api/reports/{report_meta['id']}", headers=headers).json()
        assert report["sample"]["failed_count"] == 1
        assert report["sample"]["analyzed_count"] == 1
        assert report["sample"]["collected_count"] == 2


def test_forced_reimport_reprocesses_media_and_pins_output_on_every_task(tmp_path):
    calls = []
    class Counted(LLMFixture):
        async def generate(self, segments):
            calls.append("model")
            return await super().generate(segments)

    class CountASR(ASRFixture):
        def transcribe(self, audio):
            calls.append("asr")
            return super().transcribe(audio)

    async def fetch(url, path):
        calls.append("fetch")
        return await fake_media_download(url, path)

    token = "fixture-reimport-123456789"
    auth = {"X-Analyst-Token": token}
    app = create_app(tmp_path, token)
    provider = ProviderFixture()
    app.state.worker.processor = LiveTaskProcessor(app.state.session_factory, tmp_path, provider,
        CountASR(), Counted(), fetch, provenance="test_fixture")
    with TestClient(app) as client:
        def run(force):
            task = client.post("/api/tasks", headers=auth, json={
                "input_text": "https://www.douyin.com/video/7000000000000000000",
                "force_reanalyze": force}).json()
            return until_done(client, auth, task["id"])
        first, second, last, cached = run(False), run(True), run(True), run(False)
        assert calls == ["fetch", "asr", "model"] * 3
        assert len({t["result_version"] for t in [first, second, last]}) == 3
        assert second["force_reanalyze"] and last["reused_count"] == 0
        assert cached["result_version"] == last["result_version"] and cached["reused_count"] == 1
        provider.missing_one = True
        failed = run(True)
        assert failed["status"] == "failed" and failed["result_version"] is None
        history = {t["id"]:t for t in client.get("/api/tasks", headers=auth).json()}
        assert history[first["id"]]["result_version"] == first["result_version"]
        assert len(list((tmp_path/"media").rglob("*.mp4"))) == 1


def test_profile_interleaves_independent_generators_and_pins_versions(tmp_path):
    active, clients = set(), set()
    overlap = []
    class Concurrent(LLMFixture):
        async def generate(self, segments):
            clients.add(self)
            active.add(self)
            for _ in range(100):
                if len(active)==2 or overlap:
                    break
                await asyncio.sleep(.01)
            overlap.append(len(active))
            active.remove(self)
            return await super().generate(segments)

    token = "fixture-concurrency-123456789"
    headers = {"X-Analyst-Token": token}
    app = create_app(tmp_path, token)
    app.state.worker.processor = LiveTaskProcessor(app.state.session_factory, tmp_path, ProviderFixture(),
        ASRFixture(), Concurrent(), fake_media_download, provenance="test_fixture", generator_factory=Concurrent)
    with TestClient(app) as client:
        task = client.post("/api/tasks", headers=headers, json={
            "input_text": f"https://www.douyin.com/user/{AUTHOR}", "force_reanalyze":True}).json()
        state = until_done(client, headers, task["id"])
        assert state["success_count"]==2 and state["status"]=="completed"
        assert len(clients)==2 and max(overlap)==2 and not active
        with app.state.session_factory() as session:
            for link in session.scalars(select(TaskVideoRecord)):
                assert link.result_version.endswith(task["id"])


def test_enabled_live_but_missing_explicit_opt_in_is_blocked(tmp_path, monkeypatch):
    monkeypatch.delenv("ANALYST_ENABLE_LIVE", raising=False)
    token = "test-xxxxxxx-yyyyyyyyy-zzzzzzz"
    headers = {"X-Analyst-Token": token}
    app = create_app(tmp_path, token, enable_live=True)
    with TestClient(app) as client:
        task = client.post("/api/tasks", headers=headers,
                           json={"input_text": f"https://www.douyin.com/user/{AUTHOR}"}).json()
        state = until_done(client, headers, task["id"])
        assert state["status"] == "blocked"
        assert state["error_code"] == "LIVE_PIPELINE_CONFIG_BLOCKED"


def test_errors_are_redacted():
    exc = RuntimeError("could not GET https://cdn.douyin.com/file?token=secret123 Cookie:abcd")
    safe = safe_error(exc)
    assert "secret123" not in safe
    assert "abcd" not in safe


def test_short_link_platform_denial_preserves_resolved_video_and_can_resume(tmp_path, monkeypatch):
    from app.links import ParsedLink

    class AccessDenied(Exception):
        status_code = 403

    class Provider(ProviderFixture):
        denied = True

        async def video_detail(self, url):
            if self.denied:
                raise AccessDenied("platform refused request")
            return await super().video_detail(url)

    async def resolved(_url):
        return ParsedLink(kind="video", url="https://www.douyin.com/video/7000000000000000000",
                          platform_id="7000000000000000000")

    monkeypatch.setattr("app.job_processor.resolve_short_link", resolved)
    token = "test-share-xxxxxxx-yyyyyyyyy-zzzzzzz"
    headers = {"X-Analyst-Token": token}
    app = create_app(tmp_path, token)
    provider = Provider()
    app.state.worker.processor = LiveTaskProcessor(
        app.state.session_factory, tmp_path, provider, ASRFixture(), LLMFixture(),
        fake_media_download, provenance="test_fixture",
    )
    with TestClient(app) as client:
        task = client.post("/api/tasks", headers=headers,
                           json={"input_text": "分享文本 https://v.douyin.com/abcdef/", "max_videos": 10}).json()
        blocked = until_done(client, headers, task["id"])
        assert blocked["status"] == "blocked"
        assert blocked["error_code"] == "DOUYIN_ACCESS_DENIED"
        assert "HTTP 403" in blocked["error_message"]
        assert blocked["source_kind"] == "video" and blocked["max_videos"] == 1
        assert blocked["source_url"] == "https://www.douyin.com/video/7000000000000000000"
        assert client.get(f"/api/tasks/{task['id']}/videos", headers=headers).json() == []
        provider.denied = False
        assert client.post(f"/api/tasks/{task['id']}/resume", headers=headers).status_code == 200
        done = until_done(client, headers, task["id"])
        assert done["status"] == "completed" and done["success_count"] == 1


def test_completed_media_can_be_reused_when_new_cdn_address_is_missing(tmp_path):
    from dataclasses import replace
    from app.models import AnalysisRun
    class NoMediaAddress(ProviderFixture):
        async def author_works(self, author_id, max_videos):
            works = await super().author_works(author_id, max_videos)
            return replace(works, videos=[replace(video, media_url=None) for video in works.videos])
    token = "test-reuse-xxxxxxx-yyyyyyyyy-zzzzzzz"
    headers = {"X-Analyst-Token": token}
    app = create_app(tmp_path, token)
    factory = app.state.session_factory
    app.state.worker.processor = LiveTaskProcessor(factory, tmp_path, ProviderFixture(),
        ASRFixture(), LLMFixture(), fake_media_download, provenance="test_fixture")
    with TestClient(app) as client:
        first = client.post('/api/tasks', headers=headers,
                            json={'input_text': f'https://www.douyin.com/user/{AUTHOR}'}).json()
        assert until_done(client, headers, first['id'])['status'] == 'completed'
        with factory() as session:
            original_runs = len(session.scalars(select(AnalysisRun)).all())
        app.state.worker.processor.provider = NoMediaAddress()
        second = client.post('/api/tasks', headers=headers,
                             json={'input_text': f'https://www.douyin.com/user/{AUTHOR}'}).json()
        completed = until_done(client, headers, second['id'])
        assert completed['status'] == 'completed' and completed['success_count'] == 2
        with factory() as session:
            assert len(session.scalars(select(AnalysisRun)).all()) == original_runs


def test_media_failure_is_not_an_analysis_failure(tmp_path):
    token = "test-collection-error-0123456789"
    headers = {"X-Analyst-Token": token}
    app = create_app(tmp_path, token)
    app.state.worker.processor = LiveTaskProcessor(
        app.state.session_factory, tmp_path, ProviderFixture(missing_one=True),
        ASRFixture(), LLMFixture(), fake_media_download, provenance="test_fixture")
    with TestClient(app) as client:
        task = client.post("/api/tasks", headers=headers,
            json={"input_text": "https://www.douyin.com/video/7000000000000000000"}).json()
        state = until_done(client, headers, task["id"])
        assert state["phase"] == "download_failed"
        assert "尚未开始分析" in state["error_message"]
        with app.state.session_factory() as session:
            assert session.scalar(select(VideoAnalysis)) is None


def test_model_network_stops_profile_and_preserves_materials(tmp_path):
    class Offline(LLMFixture):
        async def generate(self, _segments):
            from app.codex import CodexError
            raise CodexError("network_error", True)
    token = "test-network-code-0123456789"
    headers = {"X-Analyst-Token": token}
    app = create_app(tmp_path, token)
    app.state.worker.processor = LiveTaskProcessor(
        app.state.session_factory, tmp_path, ProviderFixture(), ASRFixture(),
        Offline(), fake_media_download, provenance="test_fixture")
    with TestClient(app) as client:
        task = client.post("/api/tasks", headers=headers,
            json={"input_text": f"https://www.douyin.com/user/{AUTHOR}"}).json()
        state = until_done(client, headers, task["id"])
        assert (state["status"], state["phase"], state["error_code"]) == (
            "blocked", "model_analysis", "MODEL_NETWORK_ERROR")
        assert "模型" in state["error_message"]
        with app.state.session_factory() as session:
            assert len(list(session.scalars(select(TaskVideoRecord)))) == 1
            assert session.scalar(select(TranscriptSegment)) is not None
            assert session.scalar(select(VideoAnalysis)) is None
