"""M1: one real media -> verified file -> ASR -> validated LLM -> immutable evidence.

Collector and UI are deliberately separate. Tests inject deterministic fakes and
label those rows as fixtures; the normal path requires actual model calls.
"""

import asyncio
import hashlib
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from .insights import InsightGenerator, anchor_insight
from .media import extract_audio, probe_media
from .models import TranscriptSegment, VideoAnalysis, VideoRecord, AnalysisRun
from .transcription import Transcriber, FasterWhisperTranscriber
from . import subtitle_track, soundtrack
from .models import AudioProfile
from .worker import TaskPaused, TaskCancelled


@dataclass(frozen=True)
class ProcessingOutcome:
    video_id: str
    status: Literal["analyzed", "no_speech"]
    transcript_version: str | None
    analysis_version: str | None
    reused_transcript: bool
    reused_analysis: bool


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            h.update(block)
    return h.hexdigest()


def version_key(prefix: str, *parts: str) -> str:
    digest = hashlib.sha256("\x00".join(parts).encode("utf8")).hexdigest()[:24]
    return f"{prefix}-{digest}"


def analysis_key(material, generator, visual, provenance, fresh_id):
    from .insights import insight_policy
    base = version_key("llm", material, getattr(generator, "cache_identity", generator.model),
                       insight_policy(generator, visual), provenance)
    return f"{base}-{fresh_id}" if fresh_id else base


def cached_result(session, video_id, key, fresh_id):
    """A forced run can resume only itself. Normal runs prefer the latest compatible output."""
    from .evidence import assert_analysis_integrity
    version = VideoAnalysis.analysis_version
    match = version == key
    if not fresh_id:
        match = match | version.like(key + "-%")
    row = session.scalar(select(VideoAnalysis).where(VideoAnalysis.video_id == video_id, match)
                         .order_by(VideoAnalysis.created_at.desc()).limit(1))
    if row:
        assert_analysis_integrity(session, row)
        return ProcessingOutcome(video_id, "analyzed", row.transcript_version, row.analysis_version,
                                 row.result.get("has_effective_speech", True), True)


async def run_analysis(factory, generator, video_id, version, material_version, materials, provenance,
                       reused, progress, checkpoint, visual=None):
    """Own the request lifecycle and evidence checks for both types of material."""
    model = generator.model[:200]
    with factory.begin() as session:
        run = AnalysisRun(video_id=video_id, analysis_version=version, model_id=model, provenance=provenance)
        session.add(run)
        session.flush()
        run_id = run.id
    try:
        if checkpoint:
            await checkpoint()
        if progress:
            progress("model_analysis")
        if visual:
            draft = await generator.generate_visual(materials, **({"checkpoint": checkpoint} if checkpoint else {}))
        else:
            draft = await generator.generate(materials)
        if progress:
            progress("verify_evidence")
        result = anchor_insight(draft, video_id, material_version, materials, provenance).model_dump(mode="json")
        status = "analyzed"
        if visual:
            result.update(visual)
            status = "joint_analyzed" if visual["has_effective_speech"] else "visual_analyzed"
        with factory.begin() as session:
            session.add(VideoAnalysis(video_id=video_id, analysis_version=version,
                        transcript_version=material_version, model_id=model, result=result))
            session.get(VideoRecord, video_id).processing_status = status
            run = session.get(AnalysisRun, run_id)
            run.status, run.metrics = "completed", getattr(generator, "last_run", {})
    except (Exception, asyncio.CancelledError) as exc:
        interrupted = isinstance(exc, (asyncio.CancelledError, TaskPaused, TaskCancelled))
        with factory.begin() as session:
            run = session.get(AnalysisRun, run_id)
            run.status = "interrupted" if interrupted else "failed"
            run.error_code = str(getattr(exc, "code", type(exc).__name__))[:100]
            run.metrics = getattr(generator, "last_run", {})
            ready = "materials_ready" if visual else "transcribed"
            session.get(VideoRecord, video_id).processing_status = ready if interrupted else "analysis_failed"
        raise
    return ProcessingOutcome(video_id, "analyzed", material_version, version, reused, False)


async def analyze_media(
    *,
    file_path: Path,
    factory: sessionmaker[Session],
    scratch_dir: Path,
    platform: str,
    platform_video_id: str,
    author_platform_id: str,
    title: str,
    source_url: str,
    transcriber: Transcriber,
    generator: InsightGenerator,
    local_caption: str = "",
    provenance: Literal["real_model", "test_fixture"] = "real_model",
    checkpoint=None,
    progress=None, fresh_id: str = "", verified_hash=None,
) -> ProcessingOutcome:
    """Persist and reuse independent stage results, preserving old versions.

    Successful ASR and LLM caches are keyed by media hash, model ID, and prompt
    version. If downstream fails, ASR remains available for the next retry.
    """
    file_path = file_path.expanduser().resolve(strict=True)
    media_info = await asyncio.to_thread(probe_media, file_path)
    if getattr(generator, "supports_visual", False):
        from .frame_sampling import MAX_DURATION_SECONDS
        duration = float(media_info.get("format", {}).get("duration", 0))
        if not 0 < duration <= MAX_DURATION_SECONDS:
            raise ValueError("每秒画面分析支持最长30分钟；请检查时长或拆分视频，未开始转写或模型请求")
    media_hash = verified_hash or await asyncio.to_thread(sha256_file, file_path)
    asr_model = getattr(transcriber, "model_version", None)
    llm_model = getattr(generator, "model", None)
    if not asr_model or not llm_model:
        raise ValueError("Transcriber.model_version and generator.model must be explicit for caching")
    use_subtitles = isinstance(transcriber, FasterWhisperTranscriber) or any(
        item.get("codec_type") == "subtitle" for item in media_info.get("streams", []))
    detect_music = isinstance(transcriber, FasterWhisperTranscriber)
    policy = subtitle_track.POLICY + ("+" + soundtrack.POLICY if detect_music else "")
    raw_version = version_key("asr", media_hash, asr_model, "pipeline-m1-v1", provenance)
    transcript_version = (version_key("subs", raw_version, policy)
                          if use_subtitles else raw_version)
    visual = getattr(generator, "supports_visual", False)
    material = transcript_version
    if visual:
        from .frame_sampling import POLICY_VERSION
        material = version_key("joint", media_hash, transcript_version, title, POLICY_VERSION, provenance,
                               *([local_caption] if local_caption else []))
    analysis_version = analysis_key(material, generator, visual, provenance, fresh_id)
    if fresh_id:
        # Separate subtitle and frame versions, retaining the original run's citations and ASR.
        raw_version = version_key("asr", raw_version, fresh_id)
        transcript_version = version_key("subs", raw_version, policy) if use_subtitles else raw_version

    with factory.begin() as session:
        video = session.scalar(select(VideoRecord).where(
            VideoRecord.platform == platform, VideoRecord.platform_video_id == platform_video_id,
        ))
        if video is None:
            video = VideoRecord(platform=platform, platform_video_id=platform_video_id,
                                author_platform_id=author_platform_id, title=title,
                                source_url=source_url)
            session.add(video)
            session.flush()
        elif video.author_platform_id != author_platform_id:
            raise ValueError("Creator identity conflicts with stored video record")
        # Never reuse previously derived results for a different media fingerprint.
        video.media_path = str(file_path)
        video.media_sha256 = media_hash
        video.processing_status = "media_ready"
        video_id = video.id
        previous = cached_result(session, video_id, analysis_version, fresh_id)
        if previous:
            video.processing_status = "analyzed"
            return previous
        stored = session.get(AudioProfile, (video_id, transcript_version)) if detect_music else None
        audio_profile = stored.profile if stored else None
        cached_segments = list(session.scalars(select(TranscriptSegment).where(
            TranscriptSegment.video_id == video_id,
            TranscriptSegment.transcript_version == transcript_version,
        ).order_by(TranscriptSegment.segment_id)))

    reused_transcript = bool(cached_segments)
    sampled = None
    async def analyze_frames(segments=()):
        from .visual import analyze_visual
        return await analyze_visual(factory=factory, scratch_dir=scratch_dir, platform=platform,
            platform_video_id=platform_video_id, author_platform_id=author_platform_id, title=title,
            source_url=source_url, generator=generator, file_path=file_path, provenance=provenance,
            transcript_segments=segments, source_transcript_version=transcript_version, local_caption=local_caption,
            reused_transcript=reused_transcript, checkpoint=checkpoint, progress=progress,
            analysis_version=analysis_version, media_hash=media_hash, duration=duration, sampled=sampled, audio_profile=audio_profile)

    if not reused_transcript:
        scratch_dir.mkdir(parents=True, exist_ok=True)
        audio_path = scratch_dir / f"{video_id}-{media_hash[:12]}.wav"
        try:
            duration_ms = round(float(media_info.get("format", {}).get("duration", 0)) * 1000)
            cues = []
            if use_subtitles:
                if progress:
                    progress("subtitle_track")
                cues = await subtitle_track.originals(file_path, media_info, duration_ms, checkpoint, progress)
            if checkpoint:
                await checkpoint()
            # Do not run ASR when the selected captions already cover the entire timeline.
            needs_speech = not cues or any(b-a >= 180 for a,b in subtitle_track.gaps(
                subtitle_track.preferred(cues,duration_ms),duration_ms))
            if needs_speech and progress:
                progress("speech_fill")
            result = None
            screened = None
            if (needs_speech or detect_music) and await asyncio.to_thread(extract_audio, file_path, audio_path, media_info) is not None:
                try:
                    if not needs_speech:
                        pass
                    elif visual:
                        from .frame_sampling import sample_video
                        from .visual import asset_directory
                        directory = asset_directory(scratch_dir, platform, platform_video_id)
                        if progress:
                            progress("speech_and_frames")
                        # Join the speech thread before unlinking its audio, even when FFmpeg fails.
                        frames_task = asyncio.create_task(sample_video(file_path, directory, duration, checkpoint))
                        try:
                            result = await asyncio.to_thread(transcriber.transcribe, audio_path)
                            sampled = await frames_task
                        finally:
                            if not frames_task.done():
                                frames_task.cancel()
                            await asyncio.gather(frames_task, return_exceptions=True)
                    else:
                        result = await asyncio.to_thread(transcriber.transcribe, audio_path)
                    if detect_music:
                        if progress:
                            progress("music")
                        screened, audio_profile = await asyncio.to_thread(
                            soundtrack.analyze_track, audio_path, result.segments if result else ())
                finally:
                    audio_path.unlink(missing_ok=True)
            if checkpoint:
                await checkpoint()
            if result and result.model_version != asr_model:
                raise ValueError("ASR model version changed during the run")
            raw = result.segments if result else ()
            if progress and use_subtitles:
                progress("subtitle_merge")
            speech = raw if screened is None else screened
            rows = (subtitle_track.combine(cues, speech, duration_ms) if cues else [
                subtitle_track.Cue(x.start_ms,x.end_ms,x.text,"asr") for x in speech])
        except Exception as exc:
            if isinstance(exc, (TaskPaused, TaskCancelled)):
                raise
            with factory.begin() as session:
                video = session.get(VideoRecord, video_id)
                if video.processing_status != "analysis_failed":
                    video.processing_status = "transcription_failed"
            raise
        with factory.begin() as session:
            if audio_profile:
                session.merge(AudioProfile(video_id=video_id, version=transcript_version, profile=audio_profile))
            if use_subtitles and raw and not session.scalar(select(TranscriptSegment.id).where(
                    TranscriptSegment.video_id == video_id, TranscriptSegment.transcript_version == raw_version)):
                for p in raw:
                    session.add(TranscriptSegment(video_id=video_id, transcript_version=raw_version,
                        segment_id=p.segment_id, start_ms=p.start_ms, end_ms=p.end_ms,
                        text=p.text, model_version=asr_model[:120]))
        if not rows:
            with factory.begin() as session:
                session.get(VideoRecord, video_id).processing_status = "no_speech"
            if visual:
                return await analyze_frames()
            return ProcessingOutcome(video_id, "no_speech", None, None, False, False)
        with factory.begin() as session:
            for index, part in enumerate(rows):
                if part.end_ms <= part.start_ms or part.start_ms < 0 or not part.text.strip():
                    raise ValueError("Subtitle contains invalid segment")
                session.add(TranscriptSegment(
                    video_id=video_id, transcript_version=transcript_version,
                    segment_id=index if use_subtitles else raw[index].segment_id, start_ms=part.start_ms,
                    end_ms=part.end_ms, text=part.text, model_version={
                        "embedded":"embedded-v1","ocr":"screen-ocr-v1"
                    }.get(part.source,asr_model[:120]),
                ))
            session.get(VideoRecord, video_id).processing_status = "transcribed"

    with factory() as session:
        segments = list(session.scalars(select(TranscriptSegment).where(
            TranscriptSegment.video_id == video_id,
            TranscriptSegment.transcript_version == transcript_version,
        ).order_by(TranscriptSegment.segment_id)))
    if not segments:
        raise RuntimeError("Transcript cache unexpectedly empty")
    if visual:
        return await analyze_frames(segments)
    return await run_analysis(factory, generator, video_id, analysis_version, transcript_version,
                              segments, provenance, reused_transcript, progress, checkpoint)


async def analyze_local_file(
    path: Path, factory: sessionmaker[Session], scratch_dir: Path,
    transcriber: Transcriber, generator: InsightGenerator,
    provenance: Literal["real_model", "test_fixture"] = "real_model",
) -> ProcessingOutcome:
    if not path.is_file():
        raise FileNotFoundError(path)
    content_sha = await asyncio.to_thread(sha256_file, path)
    return await analyze_media(
        file_path=path, factory=factory, scratch_dir=scratch_dir,
        platform="local" if provenance == "real_model" else "test_fixture",
        platform_video_id=content_sha,
        author_platform_id="local-file-no-platform-author",
        title=path.name, source_url=f"local://sha256/{content_sha}",
        transcriber=transcriber, generator=generator, provenance=provenance,
    )
