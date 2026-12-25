"""Synthetic images/video and fake vision, separated from real sample acceptance."""

import asyncio
import hashlib
import hmac
import subprocess
import time

from fastapi.testclient import TestClient
import pytest
from sqlalchemy import select
from app.main import create_app
from app.models import VideoAnalysis, VisualMaterial, TranscriptSegment
from app.pipeline import analyze_media
from app.evidence import assert_analysis_integrity, segments_for_version, subtitles_text
from app.media import subprocess_options


class Vision:
    supports_visual = True
    model = "fixture-vision"
    cache_identity = "fixture-vision-v1"
    calls = 0
    last_run = {}

    async def generate_visual(self, materials):
        self.calls += 1
        self.last_run = {"requests": 1, "provider": "test_fixture"}
        assert any(item.source_kind == "frame" and item.asset_path for item in materials)
        return {"summary": "合成画面", "summary_segment_ids": [1], "primary_domain": "测试",
                "secondary_topics": [], "content_format": "画面", "key_claims": [],
                "explicitly_stated_preferences": [], "discussed_entities": []}


def test_silent_video_uses_real_frames_not_fabricated_subtitles_and_preserves_cache(tmp_path):
    path = tmp_path / "silent.mp4"
    subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-f", "lavfi", "-i",
                    "color=c=blue:s=160x120:r=10:d=2", "-c:v", "mpeg4", str(path)],
                   check=True, capture_output=True, **subprocess_options())
    token = "fixture-visual-local-token-123456789"
    app = create_app(tmp_path / "data", token)
    factory = app.state.session_factory
    generator = Vision()
    class ASR:
        model_version = "fixture-no-audio"
        def transcribe(self, _):
            pytest.fail("The synthetic file has no audio stream")
    kwargs = dict(file_path=path, factory=factory, scratch_dir=tmp_path / "scratch", platform="test_fixture",
        platform_video_id="visual-fixture", author_platform_id="fixture", title="原始作品文案",
        source_url="fixture://visual", transcriber=ASR(), generator=generator, provenance="test_fixture")
    result = asyncio.run(analyze_media(**kwargs))
    assert result.status == "analyzed" and result.transcript_version.startswith("joint-")
    with factory() as session:
        row = session.scalar(select(VideoAnalysis).where(VideoAnalysis.video_id == result.video_id))
        assert_analysis_integrity(session, row)
        refs = row.result["summary_evidence"]
        assert refs[0]["source_kind"] == "frame" and refs[0]["asset_id"]
        materials = segments_for_version(session, result.video_id, result.transcript_version)
        assert len(materials) == 4 and materials[0].source_kind == "caption"
        assert materials[0].start_ms is None and materials[0].end_ms is None
        assert all(item.end_ms is None for item in materials)
        assert not list(session.scalars(select(TranscriptSegment)))
        with pytest.raises(ValueError, match="不是语音字幕"):
            subtitles_text(materials, "srt")
        asset_id, asset_path = materials[1].id, materials[1].asset_path
    repeated = asyncio.run(analyze_media(**kwargs))
    assert repeated.reused_analysis and generator.calls == 1
    phases = []
    fresh = asyncio.run(analyze_media(**kwargs, fresh_id="new-task", progress=phases.append))
    assert not fresh.reused_analysis and fresh.transcript_version != result.transcript_version
    assert fresh.analysis_version != result.analysis_version
    assert phases[-3:] == ["sample_frames", "model_analysis", "verify_evidence"]
    resumed = asyncio.run(analyze_media(**kwargs, fresh_id="new-task"))
    assert resumed.reused_analysis and resumed.analysis_version == fresh.analysis_version
    assert generator.calls == 2
    from app.models import TaskRecord, TaskVideoRecord
    from app.reporting import build_creator_report
    with factory.begin() as session:
        task = TaskRecord(platform="test_fixture", input_text="fixture", source_url="fixture://creator", source_kind="profile", max_videos=10,
                          status="completed", stop_reason="end_of_list")
        session.add(task); session.flush()
        session.add(TaskVideoRecord(task_id=task.id, video_id=result.video_id, phase="analysis", status="completed"))
        session.flush()
        report = build_creator_report(session, task.id)
        assert report.result["sample"]["no_speech_total_count"] == 1
        assert report.result["sample"]["no_speech_visual_count"] == 1
        assert report.result["sample"]["unanalysed_count"] == 0
    headers = {"X-Analyst-Token": token}
    expires = int(time.time()) + 300
    signature = hmac.new(token.encode(), f"{asset_id}:{expires}".encode(), hashlib.sha256).hexdigest()
    image_url = f"/media/{asset_id}?expires={expires}&signature={signature}"
    with TestClient(app) as client:
        evidence = client.get(f"/api/videos/{result.video_id}/evidence/{result.transcript_version}/1", headers=headers)
        assert evidence.status_code == 200 and evidence.json()["source_kind"] == "frame"
        assert "asset_path" not in evidence.json()
        assert client.get(f"/api/videos/{result.video_id}/subtitles/{result.transcript_version}/srt", headers=headers).status_code == 409
        assert client.get(image_url).status_code == 200
        assert client.get(image_url + "bad").status_code == 403
        from pathlib import Path
        Path(asset_path).write_bytes(b"tampered")
        assert client.get(image_url).status_code == 409
        assert client.get(f"/api/videos/{result.video_id}/analyses/{result.analysis_version}", headers=headers).status_code == 409
