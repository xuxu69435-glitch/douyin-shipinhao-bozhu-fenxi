"""Offline history transfer: independent assets, preservation and atomic failure."""

import copy
from pathlib import Path
import sqlite3
import subprocess

import pytest
from sqlalchemy import select

from app.database import build_session_factory
from app.evidence import assert_analysis_integrity, assert_report_integrity
from app.history_import import file_hash, import_completed_history
from app.insights import anchor_insight
from app.media import subprocess_options
from app.models import (AnalysisRun, CreatorProfile, CreatorReport, TaskRecord, TaskVideoRecord,
                        TranscriptSegment, VideoAnalysis, VideoRecord, VisualMaterial)
from app.reporting import build_creator_report
from app.visual import jpeg_asset


@pytest.fixture
def history(tmp_path):
    source, target = tmp_path / "source", tmp_path / "desktop"
    source_factory, source_engine = build_session_factory(source)
    target_factory, target_engine = build_session_factory(target)
    media = source / "fixture.mp4"
    subprocess.run(["ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error", "-y", "-f", "lavfi",
                    "-i", "color=c=blue:s=160x120:r=4:d=1", "-c:v", "mpeg4", str(media)],
                   check=True, capture_output=True, **subprocess_options())
    image, digest = jpeg_asset(media, source / "frames", 0)
    with source_factory.begin() as session:
        task = TaskRecord(input_text="fixture", source_url="fixture://creator", source_kind="profile", platform="test_fixture",
                          max_videos=10, status="completed", success_count=1, stop_reason="end_of_list")
        unselected = TaskRecord(input_text="not selected", source_url="fixture://other", source_kind="video",
                                max_videos=10, status="paused")
        video = VideoRecord(platform="test_fixture", platform_video_id="history-fixture", author_platform_id="fixture",
                            title="原始文案", source_url="fixture://video", media_path=str(media), media_sha256=file_hash(media))
        session.add_all([task, unselected, video]); session.flush()
        session.add(CreatorProfile(platform="test_fixture", platform_author_id="fixture", display_name="合成博主"))
        original = TranscriptSegment(video_id=video.id, transcript_version="asr-fixture", segment_id=0,
                                     start_ms=0, end_ms=800, text="合成字幕", model_version="fixture")
        spoken = VisualMaterial(video_id=video.id, transcript_version="joint-fixture", segment_id=0,
                                source_kind="asr", text=original.text, start_ms=0, end_ms=800)
        frame = VisualMaterial(video_id=video.id, transcript_version="joint-fixture", segment_id=1,
                               source_kind="frame", text="合成画面", start_ms=0, asset_path=str(image), asset_sha256=digest)
        session.add_all([original, spoken, frame]); session.flush()
        raw = {"summary": "合成字幕与画面", "summary_segment_ids": [0, 1], "primary_domain": "测试",
               "secondary_topics": [], "content_format": "合成视频", "key_claims": [],
               "explicitly_stated_preferences": [], "discussed_entities": [],
               "visual_observations": [{"category": "composition", "text": "合成蓝色画面", "segment_ids": [1]}]}
        result = anchor_insight(raw, video.id, "joint-fixture", [spoken, frame], "test_fixture").model_dump(mode="json")
        result.update(analysis_basis="multimodal", has_effective_speech=True, source_transcript_version="asr-fixture")
        session.add(VideoAnalysis(video_id=video.id, analysis_version="joint-analysis-fixture",
                                  transcript_version="joint-fixture", model_id="fixture", result=result))
        session.add(AnalysisRun(video_id=video.id, analysis_version="joint-analysis-fixture", model_id="fixture",
                                provenance="test_fixture", status="completed", metrics={"requests": 0}))
        session.add(TaskVideoRecord(task_id=task.id, video_id=video.id, phase="analysis", status="completed"))
        session.flush()
        build_creator_report(session, task.id)
        task_id, video_id = task.id, video.id
        source_video = dict(session.execute(select(VideoRecord.__table__)).mappings().one())
        source_asr = dict(session.execute(select(TranscriptSegment.__table__)).mappings().one())
    with target_factory.begin() as session:
        old_task = TaskRecord(input_text="user original", source_url="fixture://original", source_kind="video",
                              max_videos=10, status="failed", error_code="FIXTURE_OLD_FAILURE")
        session.add(old_task); session.flush(); old_task_id = old_task.id
    (target / "settings-sentinel").write_bytes(b"preserve-existing-config")
    source_engine.dispose(); target_engine.dispose()
    return source, target, task_id, video_id, old_task_id, source_video, source_asr


def test_history_import_preserves_originals_repairs_media_and_is_independent_and_idempotent(history):
    source, target, task_id, video_id, original_id, video_row, asr_row = history
    factory, engine = build_session_factory(target)
    video_row["media_path"] = str(target / "missing-old-media.mp4")
    with factory.begin() as session:
        session.execute(VideoRecord.__table__.insert(), [video_row])
        session.execute(TranscriptSegment.__table__.insert(), [asr_row])
    engine.dispose()
    result = import_completed_history([(source, [task_id])], target)
    assert (result["selected_tasks"], result["selected_videos"], result["selected_reports"]) == (1, 1, 1)
    assert result["copied_evidence_files"] == 2 and result["model_requests"] == 0
    with sqlite3.connect(result["backup_path"]) as backup:
        assert backup.execute("select id from tasks").fetchall() == [(original_id,)]
        assert backup.execute("select count(*) from video_analyses").fetchone()[0] == 0
    repeated = import_completed_history([(source, [task_id])], target)
    assert repeated["inserted"] == {} and repeated["copied_evidence_files"] == 0
    source.rename(source.with_name("source-offline"))
    factory, engine = build_session_factory(target)
    try:
        with factory() as session:
            assert len(list(session.scalars(select(TaskRecord)))) == 2
            assert session.get(TaskRecord, original_id).error_code == "FIXTURE_OLD_FAILURE"
            assert session.get(CreatorProfile, ("test_fixture", "fixture")).display_name == "合成博主"
            video = session.get(VideoRecord, video_id)
            assert video.processing_status == "joint_analyzed"
            assert Path(video.media_path).is_relative_to(target)
            assert file_hash(video.media_path) == video.media_sha256
            assert len(list(session.scalars(select(TranscriptSegment)))) == 1
            assert session.scalar(select(AnalysisRun)).provenance == "test_fixture"
            analysis = session.scalar(select(VideoAnalysis))
            assert analysis.result["provenance"] == "test_fixture"
            assert_analysis_integrity(session, analysis)
            assert_report_integrity(session, session.scalar(select(CreatorReport)).result)
    finally:
        engine.dispose()
    assert (target / "settings-sentinel").read_bytes() == b"preserve-existing-config"


def test_history_import_accepts_legacy_sources_without_creator_metadata(history):
    source, target, task_id, _, _, _, _ = history
    _, engine = build_session_factory(source)
    CreatorProfile.__table__.drop(engine)
    engine.dispose()
    result = import_completed_history([(source, [task_id])], target)
    assert result["selected_reports"] == 1 and result["analysis_and_report_evidence_verified"]
    assert "creator_profiles" not in result["inserted"]


def test_history_import_reads_pre_platform_source_without_modifying_it(history):
    source, target, task_id, _, _, _, _ = history
    with sqlite3.connect(source / "analyst.sqlite3") as connection:
        connection.execute("ALTER TABLE tasks DROP COLUMN platform")
        connection.execute("ALTER TABLE videos DROP COLUMN source_metadata")
    before = file_hash(source / "analyst.sqlite3")
    # A pre-platform desktop target must also migrate inside the import transaction.
    with sqlite3.connect(target / "analyst.sqlite3") as connection:
        connection.execute("ALTER TABLE tasks DROP COLUMN platform")
        connection.execute("ALTER TABLE videos DROP COLUMN source_metadata")
    result = import_completed_history([(source, [task_id])], target)
    assert result["selected_reports"] == 1 and result["analysis_and_report_evidence_verified"]
    assert file_hash(source / "analyst.sqlite3") == before
    with sqlite3.connect(target / "analyst.sqlite3") as connection:
        assert connection.execute("SELECT platform FROM tasks WHERE id=?", (task_id,)).fetchone() == ("douyin",)


def test_history_import_bad_reference_rolls_back_rows_and_copied_files(history):
    source, target, task_id, _, original_id, _, _ = history
    factory, engine = build_session_factory(source)
    with factory.begin() as session:
        report = session.scalar(select(CreatorReport))
        result = copy.deepcopy(report.result)
        result["main_directions"][0]["evidence"][0]["analysis_version"] = "missing-analysis"
        report.result = result
    engine.dispose()
    with pytest.raises(ValueError, match="分析版本"):
        import_completed_history([(source, [task_id])], target)
    with sqlite3.connect(target / "analyst.sqlite3") as database:
        assert database.execute("select id from tasks").fetchall() == [(original_id,)]
        assert database.execute("select count(*) from videos").fetchone()[0] == 0
        assert database.execute("select count(*) from video_analyses").fetchone()[0] == 0
    assert not list((target / "media").rglob("*.mp4"))
    assert not list((target / "visual").rglob("*.jpg"))
    assert len(list((target / "backups").glob("*.sqlite3"))) == 1


def test_history_import_rejects_active_target_and_conflicting_work_identity(history):
    source, target, task_id, _, original_id, video_row, _ = history
    factory, engine = build_session_factory(target)
    with factory.begin() as session:
        session.get(TaskRecord, original_id).status = "queued"
    with pytest.raises(ValueError, match="排队任务"):
        import_completed_history([(source, [task_id])], target)
    with factory.begin() as session:
        session.get(TaskRecord, original_id).status = "failed"
        video_row["id"] = "independent-existing-video-id"
        session.execute(VideoRecord.__table__.insert(), [video_row])
    engine.dispose()
    with pytest.raises(ValueError, match="不同内部ID"):
        import_completed_history([(source, [task_id])], target)
    with sqlite3.connect(target / "analyst.sqlite3") as database:
        assert database.execute("select id,status from tasks").fetchall() == [(original_id, "failed")]
        assert database.execute("select id from videos").fetchall() == [("independent-existing-video-id",)]
