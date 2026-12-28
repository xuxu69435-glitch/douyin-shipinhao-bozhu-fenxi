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
from .api_transcription import ApiTranscriber
from . import subtitle_track, soundtrack
from .models import AudioProfile
from .worker import TaskPaused, TaskCancelled
from .live_progress import bind_video, emit, timed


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
        with timed("模型分析"):
            if visual:
                draft = await generator.generate_visual(materials, **({"checkpoint": checkpoint} if checkpoint else {}))
            else:
                draft = await generator.generate(materials)
        if checkpoint:
            await checkpoint()
        emit("status", "正在核对材料引用与时间位置")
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


async def _audio_thread(function, *args):
    # Cancelling a to_thread await does not stop the underlying native call.
    # Do not unlink a WAV while FFmpeg, Whisper or YAMNet still has it open.
    job = asyncio.create_task(asyncio.to_thread(function, *args))
    try:
        return await asyncio.shield(job)
    except asyncio.CancelledError:
        await asyncio.gather(job, return_exceptions=True)
        raise


async def checked_audio_job(function, checkpoint):
    """Run blocking ASR while checking task state on the owner loop before every upload."""
    loop = asyncio.get_running_loop()
    owner = asyncio.current_task()

    async def before_upload():
        if owner.cancelling():
            raise TaskCancelled()
        if checkpoint:
            await checkpoint()

    def check():
        asyncio.run_coroutine_threadsafe(before_upload(), loop).result()

    return await _audio_thread(function, check)


async def _prepare_tracks(path, audio_path, info, transcriber, use_subtitles, detect_music,
                          frame_directory, checkpoint, progress):
    from .frame_sampling import sample_video
    duration = float(info.get("format", {}).get("duration", 0))
    duration_ms = round(duration * 1000)
    low = getattr(transcriber, "low_memory", False)
    via_api = isinstance(transcriber, ApiTranscriber)
    if low:
        emit("status", "低内存模式 · 语音 API，逐条处理作品" if via_api else "低内存模式 · tiny 语音识别，逐条处理作品")
    priority = []
    if use_subtitles:
        if progress:
            progress("subtitle_track")
        emit("status", "正在检查内嵌字幕")
        priority = await asyncio.to_thread(subtitle_track.embedded, path, info, duration_ms)
    if checkpoint:
        await checkpoint()

    def needs_speech(cues):
        return not cues or any(b - a >= 180 for a, b in subtitle_track.gaps(
            subtitle_track.preferred(cues, duration_ms), duration_ms))

    speech = needs_speech(priority)
    if not speech:
        emit("status", "内嵌字幕已覆盖全片，跳过画面识别和语音转写")
    elif use_subtitles:
        emit("status", "正在并行提取画面字幕与音轨")
    if progress and speech:
        progress("subtitle_parallel" if use_subtitles else "speech_fill")

    async def read_screen():
        if not use_subtitles or not speech:
            return priority
        with timed("画面字幕识别"):
            return await subtitle_track.screen(path, priority, duration_ms, checkpoint, None, low_memory=low)

    async def frames():
        if frame_directory is None:
            return None
        emit("status", "正在提取关键帧和连续画面")
        with timed("提取画面"):
            return await sample_video(path, frame_directory, duration, checkpoint, low_memory=low)

    async def recognize(screen_task):
        emit("status", "正在通过语音 API 转写音轨" if via_api else "正在识别语音")
        try:
            with timed("语音识别"):
                if via_api:
                    return await checked_audio_job(
                        lambda check: transcriber.transcribe(audio_path, checkpoint=check), checkpoint)
                return await _audio_thread(transcriber.transcribe, audio_path)
        except (TaskPaused, TaskCancelled):
            raise
        except Exception:
            # An unavailable speech engine must not block a complete OCR track.
            if needs_speech(await screen_task):
                raise
            emit("status", "语音识别不可用，画面字幕已覆盖全片")

    async def music():
        emit("status", "正在区分讲话与背景音乐")
        with timed("音轨筛选"):
            return await _audio_thread(soundtrack.detect, audio_path)

    async def audio(screen_task):
        result = profile = screened = None
        if not (speech or detect_music):
            return result, screened, profile
        try:
            with timed("提取音轨"):
                audio_file = await _audio_thread(extract_audio, path, audio_path, info)
            if audio_file is None:
                emit("status", "未检测到音轨，跳过语音转写")
                return result, screened, profile
            if speech and (not screen_task.done() or needs_speech(screen_task.result())):
                if checkpoint:
                    await checkpoint()
                if via_api and detect_music:
                    # Detect sound locally during the network wait. Join both readers before unlink.
                    async with asyncio.TaskGroup() as group:
                        detection = group.create_task(music())
                        transcription = group.create_task(recognize(screen_task))
                    result = transcription.result()
                    screened, profile = soundtrack.classify(*detection.result(), result.segments if result else ())
                    return result, screened, profile
                result = await recognize(screen_task)
            if detect_music:
                if checkpoint:
                    await checkpoint()
                emit("status", "正在区分讲话与背景音乐")
                with timed("音轨筛选"):
                    screened, profile = await _audio_thread(
                        soundtrack.analyze_track, audio_path, result.segments if result else ())
            return result, screened, profile
        finally:
            audio_path.unlink(missing_ok=True)

    try:
        async with asyncio.TaskGroup() as group:
            screen_task = group.create_task(read_screen())
            speech_task = group.create_task(audio(screen_task))
            frame_task = None if low else group.create_task(frames())
    except ExceptionGroup as errors:
        error = errors
        while isinstance(error, ExceptionGroup):
            error = error.exceptions[0]
        raise error from None
    if checkpoint:
        await checkpoint()
    # Limit decoder overlap on small hosts. The priority of subtitles is
    # deterministic even when the three branches complete in different orders.
    if low and frame_directory is not None and progress:
        progress("sample_frames")
    sampled = await frames() if low else frame_task.result()
    result, screened, profile = speech_task.result()
    return screen_task.result(), result, screened, profile, sampled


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
    detect_music = isinstance(transcriber, (FasterWhisperTranscriber, ApiTranscriber))
    use_subtitles = detect_music or any(
        item.get("codec_type") == "subtitle" for item in media_info.get("streams", []))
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
        bind_video(video_id, title)
        previous = cached_result(session, video_id, analysis_version, fresh_id)
        if previous:
            emit("status", "已核对并复用相同材料的历史报告")
            video.processing_status = "analyzed"
            return previous
        stored = session.get(AudioProfile, (video_id, transcript_version)) if detect_music else None
        audio_profile = stored.profile if stored else None
        cached_segments = list(session.scalars(select(TranscriptSegment).where(
            TranscriptSegment.video_id == video_id,
            TranscriptSegment.transcript_version == transcript_version,
        ).order_by(TranscriptSegment.segment_id)))

    reused_transcript = bool(cached_segments)
    if reused_transcript:
        emit("status", f"复用已保存的 {len(cached_segments)} 段字幕")
    sampled = None
    async def analyze_frames(segments=()):
        from .visual import analyze_visual
        return await analyze_visual(factory=factory, scratch_dir=scratch_dir, platform=platform,
            platform_video_id=platform_video_id, author_platform_id=author_platform_id, title=title,
            source_url=source_url, generator=generator, file_path=file_path, provenance=provenance,
            transcript_segments=segments, source_transcript_version=transcript_version, local_caption=local_caption,
            reused_transcript=reused_transcript, checkpoint=checkpoint, progress=progress,
            analysis_version=analysis_version, media_hash=media_hash, duration=duration, sampled=sampled,
            audio_profile=audio_profile, low_memory=getattr(transcriber, "low_memory", False))

    if not reused_transcript:
        scratch_dir.mkdir(parents=True, exist_ok=True)
        audio_path = scratch_dir / f"{video_id}-{media_hash[:12]}.wav"
        try:
            duration_ms = round(float(media_info.get("format", {}).get("duration", 0)) * 1000)
            from .visual import asset_directory
            directory = asset_directory(scratch_dir, platform, platform_video_id) if visual else None
            with timed("材料准备合计"):
                cues, result, screened, audio_profile, sampled = await _prepare_tracks(
                    file_path, audio_path, media_info, transcriber, use_subtitles, detect_music,
                    directory, checkpoint, progress)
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
            emit("status", f"字幕合并完成，共 {len(rows)} 段")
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
        transcriber=transcriber, generator=generator, provenance=provenance, verified_hash=content_sha,
    )
