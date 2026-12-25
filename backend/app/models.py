"""Task metadata and separate per-video / evidence-version persistence."""

import datetime as dt
import uuid

from sqlalchemy import Boolean, DateTime, ForeignKey, Index, Integer, JSON, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from .database import Base


def now_utc() -> dt.datetime:
    return dt.datetime.now(dt.timezone.utc)


def new_id() -> str:
    return str(uuid.uuid4())


class TaskRecord(Base):
    __tablename__ = "tasks"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    input_text: Mapped[str] = mapped_column(Text)
    source_url: Mapped[str] = mapped_column(String(2048))
    source_kind: Mapped[str] = mapped_column(String(20))
    platform: Mapped[str] = mapped_column(String(24), default="douyin", server_default="douyin")
    platform_id: Mapped[str | None] = mapped_column(String(200), nullable=True)
    force_reanalyze: Mapped[bool] = mapped_column(Boolean, default=False, server_default="0")
    max_videos: Mapped[int] = mapped_column(Integer)
    status: Mapped[str] = mapped_column(String(20), default="queued", index=True)
    phase: Mapped[str] = mapped_column(String(32), default="waiting_for_collector")
    success_count: Mapped[int] = mapped_column(Integer, default=0)
    failure_count: Mapped[int] = mapped_column(Integer, default=0)
    no_speech_count: Mapped[int] = mapped_column(Integer, default=0)
    stop_reason: Mapped[str | None] = mapped_column(String(120), nullable=True)
    error_code: Mapped[str | None] = mapped_column(String(100), nullable=True)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), default=now_utc)
    updated_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), default=now_utc, onupdate=now_utc)


class Experiment(Base):
    __tablename__ = "experiments"
    task_id: Mapped[str] = mapped_column(ForeignKey("tasks.id", ondelete="CASCADE"), primary_key=True)
    payload: Mapped[dict] = mapped_column(JSON)


class AudioProfile(Base):
    __tablename__ = "audio_profiles"
    video_id: Mapped[str] = mapped_column(ForeignKey("videos.id", ondelete="CASCADE"), primary_key=True)
    version: Mapped[str] = mapped_column(String(80), primary_key=True)
    profile: Mapped[dict] = mapped_column(JSON)


class ReviewOutput(Base):
    """Pin the exact review selected by this task, including cache hits."""
    __tablename__ = "review_outputs"

    task_id: Mapped[str] = mapped_column(ForeignKey("tasks.id", ondelete="CASCADE"), primary_key=True)
    analysis_version: Mapped[str] = mapped_column(String(80))


class CreatorProfile(Base):
    __tablename__ = "creator_profiles"

    platform: Mapped[str] = mapped_column(String(24), primary_key=True)
    platform_author_id: Mapped[str] = mapped_column(String(200), primary_key=True)
    display_name: Mapped[str] = mapped_column(String(120))
    updated_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), default=now_utc, onupdate=now_utc)


class VideoRecord(Base):
    __tablename__ = "videos"
    __table_args__ = (UniqueConstraint("platform", "platform_video_id", name="uq_platform_video"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    platform: Mapped[str] = mapped_column(String(24), default="douyin")
    platform_video_id: Mapped[str] = mapped_column(String(200))
    author_platform_id: Mapped[str] = mapped_column(String(200))
    title: Mapped[str] = mapped_column(Text, default="")
    published_at: Mapped[dt.datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    source_url: Mapped[str] = mapped_column(Text)
    media_path: Mapped[str | None] = mapped_column(Text, nullable=True)
    media_sha256: Mapped[str | None] = mapped_column(String(64), nullable=True)
    processing_status: Mapped[str] = mapped_column(String(25), default="discovered")
    source_metadata: Mapped[dict] = mapped_column(JSON, default=dict, server_default="{}")

    @property
    def has_media(self):
        return bool(self.media_path)


class TaskVideoRecord(Base):
    __tablename__ = "task_videos"
    __table_args__ = (UniqueConstraint("task_id", "video_id", name="uq_task_video"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    task_id: Mapped[str] = mapped_column(ForeignKey("tasks.id", ondelete="CASCADE"), index=True)
    video_id: Mapped[str] = mapped_column(ForeignKey("videos.id", ondelete="CASCADE"), index=True)
    result_version: Mapped[str | None] = mapped_column(String(80))
    phase: Mapped[str] = mapped_column(String(35), default="discovered")
    status: Mapped[str] = mapped_column(String(20), default="queued")
    error_code: Mapped[str | None] = mapped_column(String(100), nullable=True)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)


class TranscriptSegment(Base):
    __tablename__ = "transcript_segments"
    __table_args__ = (UniqueConstraint("video_id", "transcript_version", "segment_id", name="uq_segment_version"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    video_id: Mapped[str] = mapped_column(ForeignKey("videos.id", ondelete="CASCADE"), index=True)
    transcript_version: Mapped[str] = mapped_column(String(80))
    segment_id: Mapped[int] = mapped_column(Integer)
    start_ms: Mapped[int] = mapped_column(Integer)
    end_ms: Mapped[int] = mapped_column(Integer)
    text: Mapped[str] = mapped_column(Text)
    model_version: Mapped[str] = mapped_column(String(120))


    @property
    def source_kind(self):
        if self.model_version == "embedded-v1":
            return "embedded"
        if self.model_version == "screen-ocr-v1":
            return "ocr"
        return "asr"


class VideoAnalysis(Base):
    __tablename__ = "video_analyses"
    __table_args__ = (UniqueConstraint("video_id", "analysis_version", name="uq_analysis_version"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    video_id: Mapped[str] = mapped_column(ForeignKey("videos.id", ondelete="CASCADE"), index=True)
    analysis_version: Mapped[str] = mapped_column(String(80))
    transcript_version: Mapped[str] = mapped_column(String(80))
    model_id: Mapped[str] = mapped_column(String(200))
    result: Mapped[dict] = mapped_column(JSON)
    created_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), default=now_utc)


class VisualMaterial(Base):
    # Versioned visual materials and exact copies linked to the original ASR version.
    __tablename__ = "visual_materials"
    __table_args__ = (UniqueConstraint("video_id", "transcript_version", "segment_id", name="uq_visual_version"),)
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    video_id: Mapped[str] = mapped_column(ForeignKey("videos.id", ondelete="CASCADE"), index=True)
    transcript_version: Mapped[str] = mapped_column(String(80))
    segment_id: Mapped[int] = mapped_column(Integer)
    source_kind: Mapped[str] = mapped_column(String(16))
    text: Mapped[str] = mapped_column(Text)
    start_ms: Mapped[int | None] = mapped_column(Integer, nullable=True)
    end_ms: Mapped[int | None] = mapped_column(Integer, nullable=True)
    asset_path: Mapped[str | None] = mapped_column(Text, nullable=True)
    asset_sha256: Mapped[str | None] = mapped_column(String(64), nullable=True)

    @property
    def asset_id(self):
        return self.id if self.asset_path else None

    @property
    def model_version(self):
        return {"asr":"copied-original-asr-v1","embedded":"embedded-v1","ocr":"screen-ocr-v1"}.get(
            self.source_kind,"original-visual-material-v1")


class CreatorReport(Base):
    __tablename__ = "creator_reports"
    __table_args__ = (UniqueConstraint("task_id", "report_version", name="uq_report_version"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    task_id: Mapped[str] = mapped_column(ForeignKey("tasks.id", ondelete="CASCADE"), index=True)
    report_version: Mapped[str] = mapped_column(String(80))
    evidence_version: Mapped[str] = mapped_column(String(80))
    result: Mapped[dict] = mapped_column(JSON)
    created_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), default=now_utc)


class LocalBrief(Base):
    __tablename__ = "local_briefs"
    task_id: Mapped[str] = mapped_column(ForeignKey("tasks.id", ondelete="CASCADE"), primary_key=True)
    caption: Mapped[str] = mapped_column(Text)


class Verification(Base):
    """Append-only, version-specific human annotations. Never change a generated claim."""
    __tablename__ = "verifications"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    analysis_id: Mapped[str] = mapped_column(ForeignKey("video_analyses.id", ondelete="CASCADE"), index=True)
    target: Mapped[str] = mapped_column(String(64))
    verdict: Mapped[str] = mapped_column(String(16))
    note: Mapped[str] = mapped_column(Text)
    segment_ids: Mapped[list] = mapped_column(JSON)
    created_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), default=now_utc)


class AnalysisRun(Base):
    __tablename__ = "analysis_runs"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    video_id: Mapped[str] = mapped_column(ForeignKey("videos.id", ondelete="CASCADE"), index=True)
    analysis_version: Mapped[str] = mapped_column(String(80))
    model_id: Mapped[str] = mapped_column(String(200))
    provenance: Mapped[str] = mapped_column(String(20))
    status: Mapped[str] = mapped_column(String(20), default="running")
    error_code: Mapped[str | None] = mapped_column(String(100), nullable=True)
    metrics: Mapped[dict] = mapped_column(JSON, default=dict)
    created_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), default=now_utc)


Index("ix_segments_lookup", TranscriptSegment.video_id, TranscriptSegment.transcript_version, TranscriptSegment.start_ms)
