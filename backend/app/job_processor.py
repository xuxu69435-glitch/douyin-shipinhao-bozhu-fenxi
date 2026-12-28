"""Opt-in real F2 -> media -> ASR -> model -> versioned creator report.

Never selected by default. The desktop host must set ANALYST_ENABLE_LIVE=1
and provide authorized access and model credentials. No crawling is triggered
by module import or tests. One worker owns the queue. Each active model request has an isolated generator.
"""

import asyncio
import re
import datetime as dt
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Protocol

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from .collector import AuthorWorks, F2Collector, VideoCandidate
from .links import ParsedLink, resolve_short_link
from .media import download_verified_media, download_media_candidates
from .models import CreatorProfile, TaskRecord, TaskVideoRecord, VideoRecord
from .pipeline import analyze_media, sha256_file
from .api_transcription import ApiTranscriptionError
from .reporting import build_creator_report
from .resources import configured_transcriber
from .live_progress import bind_video, emit, timed
from .worker import PrerequisiteMissing, WorkerControl, TaskPaused, TaskCancelled


class CollectionProvider(Protocol):
    async def profile_id(self, profile_url: str) -> str: ...
    async def video_detail(self, video_url: str) -> VideoCandidate: ...
    async def author_works(self, author_id: str, max_videos: int) -> AuthorWorks: ...


def safe_error(error: Exception) -> str:
    """Avoid embedding URL query signatures or credentials in saved failures."""
    value = str(error)
    value = re.sub(r"https?://[^\s]+", "[source-url-redacted]", value)
    value = re.sub(r"(?i)(?:cookie|bearer|api[_ -]?key)[=: ]+[^\s;]+", "[secret-redacted]", value)
    return value[:600]


class LiveTaskProcessor:
    def __init__(self, factory: sessionmaker[Session], data_dir: Path,
                 provider: CollectionProvider, transcriber, generator, downloader=download_verified_media,
                 provenance="real_model", *, platform="douyin", generator_factory=None):
        self.factory = factory
        self.data_dir = data_dir
        self.provider = provider
        if platform not in {"douyin", "wxchannels"}:
            raise ValueError("Unsupported collection platform")
        self.platform = platform
        self.transcriber = transcriber
        self.generator_factory = generator_factory
        self.generator = generator
        if provenance not in ("real_model", "test_fixture"):
            raise ValueError("Unsupported provenance")
        self.downloader = downloader
        self.provenance = provenance

    def change_phase(self, task_id: str, phase: str):
        with self.factory.begin() as session:
            task = session.get(TaskRecord, task_id)
            if task:
                task.phase = phase

    def associate(self, task_id: str, candidate: VideoCandidate) -> tuple[str, str]:
        pattern = r"\d{8,25}" if self.platform == "douyin" else r"[A-Za-z0-9_-]{1,128}"
        if not re.fullmatch(pattern, candidate.platform_video_id):
            raise ValueError("平台视频ID格式不合法")
        with self.factory.begin() as session:
            video = session.scalar(select(VideoRecord).where(
                VideoRecord.platform == self.platform, VideoRecord.platform_video_id == candidate.platform_video_id,
            ))
            if video is None:
                video = VideoRecord(platform=self.platform, platform_video_id=candidate.platform_video_id,
                                    author_platform_id=candidate.author_platform_id,
                                    title=candidate.title, source_url=candidate.source_url, source_metadata=candidate.source_metadata,
                                    published_at=(dt.datetime.fromtimestamp(candidate.published_at_unix, dt.timezone.utc)
                                                  if candidate.published_at_unix is not None else None))
                session.add(video)
                session.flush()
            if video.author_platform_id != candidate.author_platform_id:
                raise ValueError("视频作者和数据库中的平台作者不一致")
            if video.published_at is None and candidate.published_at_unix is not None:
                video.published_at = dt.datetime.fromtimestamp(candidate.published_at_unix, dt.timezone.utc)
            task_video = session.scalar(select(TaskVideoRecord).where(
                TaskVideoRecord.task_id == task_id, TaskVideoRecord.video_id == video.id,
            ))
            if task_video is None:
                task_video = TaskVideoRecord(task_id=task_id, video_id=video.id)
                session.add(task_video)
                session.flush()
            return video.id, task_video.id

    def stage(self, task_id: str, task_video_id: str, phase: str, status: str,
              error: Exception | None = None, version=None):
        with self.factory.begin() as session:
            assoc = session.get(TaskVideoRecord, task_video_id)
            assoc.phase = phase
            assoc.status = status
            assoc.result_version = version
            assoc.error_code = str(getattr(error, "code", type(error).__name__))[:100] if error else None
            assoc.error_message = safe_error(error) if error else None
            task = session.get(TaskRecord, task_id)
            task.phase = phase
            if status == "running":
                return
            associated = list(session.scalars(select(TaskVideoRecord).where(TaskVideoRecord.task_id == task_id)))
            task.success_count = sum(x.status == "completed" for x in associated)
            task.failure_count = sum(x.status == "failed" for x in associated)
            task.no_speech_count = sum(x.status == "no_speech" for x in associated)

    async def resolve(self, task: TaskRecord) -> tuple[str, list[VideoCandidate], str]:
        target = ParsedLink(kind=task.source_kind, url=task.source_url,
                            platform_id=task.platform_id)
        if target.kind == "short":
            target = await resolve_short_link(target.url)
            with self.factory.begin() as session:
                record = session.get(TaskRecord, task.id)
                record.source_url = target.url
                record.source_kind = target.kind
                record.platform_id = target.platform_id
                if target.kind == "video":
                    record.max_videos = 1
        self.change_phase(task.id, "fetch_detail" if target.kind == "video" else "fetch_posts")
        if target.kind == "video":
            video = await self.provider.video_detail(target.url)
            return video.author_platform_id, [video], "single_video"
        creator_id = await self.provider.profile_id(target.url)
        if not creator_id:
            raise RuntimeError("未得到可核实的作者平台ID")
        if target.platform_id and creator_id != target.platform_id:
            raise RuntimeError("作者平台ID和主页链接不一致")
        works = await self.provider.author_works(creator_id, task.max_videos)
        return creator_id, works.videos[:task.max_videos], works.stop_reason

    async def __call__(self, task_id: str, control: WorkerControl):
        with self.factory() as session:
            task = session.get(TaskRecord, task_id)
            if not task:
                raise ValueError("Task record disappeared")
            task_snapshot = task
            if task.platform != self.platform:
                raise ValueError("任务平台与采集组件不一致")
        await control.checkpoint()
        self.change_phase(task_id, "resolve_creator")
        try:
            creator_id, candidates, stop_reason = await self.resolve(task_snapshot)
        except Exception as exc:
            status = getattr(exc, "status_code", None)
            if status in (401, 403, 429):
                raise PrerequisiteMissing(
                    "DOUYIN_ACCESS_DENIED",
                    f"链接已识别，但抖音采集组件的请求被平台拒绝（HTTP {status}）。"
                    "请检查链接在抖音中是否可访问、本机网络及采集组件；如需登录，可在设置中提供自己的 Cookie 文件。"
                    "处理后点击恢复重试，当前尚未取得可分析的视频。",
                ) from exc
            raise
        with self.factory.begin() as session:
            task = session.get(TaskRecord, task_id)
            task.platform_id = creator_id or None
            task.stop_reason = stop_reason
            if any(item.author_platform_id != creator_id for item in candidates):
                raise ValueError("平台响应包含不同作者的作品，终止批量任务")
            name = next((item.author_name for item in candidates if item.author_name), None)
            if name and creator_id:
                creator = session.get(CreatorProfile, (self.platform, creator_id))
                if creator is None:
                    session.add(CreatorProfile(platform=self.platform, platform_author_id=creator_id, display_name=name))
                else:
                    creator.display_name = name
        if not candidates:
            raise PrerequisiteMissing("NO_ACCESSIBLE_WORKS", "无法获取公开且有权处理的作品列表")
        if all(item.content_kind == "image" for item in candidates) and not getattr(self.generator, "supports_visual", False):
            raise PrerequisiteMissing("IMAGE_POSTS_NOT_SUPPORTED", "该主页或作品为图文，所选模型通道不支持图片。请选择 ChatGPT / Codex 或支持视觉的兼容 API 模型，再恢复任务。")
        fresh_id = task_id if task_snapshot.force_reanalyze else ""
        async def process(candidate, generator):
            await control.checkpoint()
            video_id, assoc_id = self.associate(task_id, candidate)
            bind_video(video_id, candidate.title)
            collecting = candidate.content_kind != "image"
            common = dict(factory=self.factory, scratch_dir=self.data_dir / "scratch",
                platform=self.platform, platform_video_id=candidate.platform_video_id,
                author_platform_id=creator_id, title=candidate.title, source_url=candidate.source_url,
                generator=generator, provenance=self.provenance, fresh_id=fresh_id,
                progress=lambda phase: self.stage(task_id, assoc_id, phase, "running"), checkpoint=control.checkpoint)
            try:
                self.stage(task_id, assoc_id, "download_media" if collecting else "visual_and_caption", "running")
                if collecting:
                    emit("status", "正在准备原片")
                    with timed("准备原片"):
                        path, digest = await self.import_media(video_id, candidate, control, fresh_id)
                    await control.checkpoint()
                    collecting = False
                    self.stage(task_id, assoc_id, "transcribe_and_analyze", "running")
                    result = await analyze_media(file_path=path, verified_hash=digest,
                                                 transcriber=self.transcriber, **common)
                else:
                    from .visual import analyze_visual
                    result = await analyze_visual(image_urls=candidate.image_urls, **common)
                if result.status == "no_speech":
                    self.stage(task_id, assoc_id, "transcription", "no_speech")
                else:
                    self.stage(task_id, assoc_id, "cached" if result.reused_analysis else "analysis",
                               "completed", version=result.analysis_version)
            except Exception as exc:
                # User pauses/cancels propagate; do not convert them to an item failure.
                if isinstance(exc, (TaskPaused, TaskCancelled, asyncio.CancelledError)):
                    raise
                if isinstance(exc, ApiTranscriptionError):
                    self.stage(task_id, assoc_id, "transcription", "blocked", exc)
                    raise PrerequisiteMissing("ASR_API_ERROR", str(exc)) from None
                if not collecting and getattr(exc, "code", None) == "network_error":
                    self.stage(task_id, assoc_id, "model_analysis", "blocked", exc)
                    raise PrerequisiteMissing("MODEL_NETWORK_ERROR",
                        "无法连接分析模型。已保留本机材料和已完成的作品，请在模型与数据设置中检查连接后重试。") from None
                if getattr(exc, "code", None) == "rate_limited":
                    self.stage(task_id, assoc_id, "analysis", "blocked", exc)
                    raise PrerequisiteMissing("MODEL_RATE_LIMITED", "模型套餐额度或速率受限，已保留字幕、画面和已完成作品；额度恢复后可继续。") from None
                self.stage(task_id, assoc_id, "download_failed" if collecting else "processing_failed", "failed", exc)
        # A single queue task owns up to three independent model clients. Never share
        # per-request evidence, token counters or cancellation state between videos.
        work = iter({c.platform_video_id: c for c in candidates}.values())
        async def consume(generator):
            for candidate in work:
                await process(candidate, generator)

        try:
            async with asyncio.TaskGroup() as group:
                group.create_task(consume(self.generator))
                if self.generator_factory and not getattr(self.transcriber, "low_memory", False):
                    for _ in range(min(2, len(candidates)-1)):
                        group.create_task(consume(self.generator_factory()))
        except ExceptionGroup as errors:
            raise errors.exceptions[0] from None
        await control.checkpoint()
        with self.factory() as session:
            completed_task = session.get(TaskRecord, task_id)
            total_success = completed_task.success_count
            total_no_speech = completed_task.no_speech_count
            is_profile = completed_task.source_kind == "profile"
            failures = list(session.scalars(select(TaskVideoRecord).where(
                TaskVideoRecord.task_id == task_id, TaskVideoRecord.status == "failed")))
        if total_success == 0 and total_no_speech == 0:
            if failures and all(item.phase == "download_failed" for item in failures):
                self.change_phase(task_id, "download_failed")
                raise RuntimeError("未能收录原片，尚未开始分析。请检查采集连接或原片的可用性。")
            self.change_phase(task_id, "processing_failed")
            from .codex import ERRORS
            reason = next((ERRORS[item.error_code] for item in failures if item.error_code in ERRORS), None)
            raise RuntimeError(reason or "本次没有可用报告。请检查原片、字幕与模型设置后重试。")
        if is_profile and total_success:
            self.change_phase(task_id, "creator_report")
            with self.factory.begin() as session:
                build_creator_report(session, task_id)
        self.change_phase(task_id, "finished")

    async def import_media(self, video_id, candidate, control, fresh_id):
        """Stage online media separately. A failed download must not damage an earlier report."""
        with self.factory() as session:
            saved = session.get(VideoRecord, video_id)
            previous = Path(saved.media_path) if saved.media_path else None
            digest = saved.media_sha256
        directory = self.data_dir / "media" / self.platform
        target = directory / f"{candidate.platform_video_id}.mp4"
        if not fresh_id and digest:
            for path in dict.fromkeys((previous, target)):
                if path and path.is_file() and await asyncio.to_thread(sha256_file, path) == digest:
                    return path, digest
        if not candidate.media_url:
            raise RuntimeError("作品详情没有获准下载的媒体地址")
        directory.mkdir(exist_ok=True, parents=True)
        with TemporaryDirectory(dir=directory) as tmp:
            incoming = Path(tmp) / target.name
            if self.platform == "wxchannels":
                await self.provider.download(candidate.media_url, incoming, checkpoint=control.checkpoint)
            else:
                await download_media_candidates([candidate.media_url, *candidate.media_urls], incoming,
                    downloader=self.downloader, checkpoint=control.checkpoint)
            await control.checkpoint()
            fingerprint = await asyncio.to_thread(sha256_file, incoming)
            if previous and previous.is_file() and fingerprint == digest:
                if await asyncio.to_thread(sha256_file, previous) == fingerprint:
                    return previous, fingerprint
            if target.exists():
                target = directory / f"{candidate.platform_video_id}-{fingerprint}.mp4"
            if target.exists():
                if await asyncio.to_thread(sha256_file, target) != fingerprint:
                    raise RuntimeError("本机原片校验未通过，已保留旧文件")
            else:
                incoming.rename(target)
            return target, fingerprint


def build_opt_in_live_processor(factory: sessionmaker[Session], data_dir: Path, configuration=None, *, platform="douyin"):
    """Explicit local opt-in; never loads a cookie from a browser or bundles it."""
    if configuration is None:
        from .runtime_settings import load_runtime_settings
        configuration = load_runtime_settings(data_dir)
    if platform == "wxchannels":
        if not configuration.enable_wxchannels:
            raise PrerequisiteMissing("WXCHANNELS_DISABLED", "请在模型与采集设置中配置并启用视频号采集服务，再恢复任务")
        from .yuanbao import channels_collector
        from .chatgpt_plan import make_review_generator
        return LiveTaskProcessor(factory, data_dir, channels_collector(configuration, data_dir),
            configured_transcriber(configuration), make_review_generator(configuration, data_dir),
            platform="wxchannels", generator_factory=lambda: make_review_generator(configuration, data_dir))
    if platform != "douyin":
        raise ValueError("Unsupported collection platform")
    if not configuration.enable_live:
        raise RuntimeError("Live collector was not explicitly enabled")
    from .chatgpt_plan import make_review_generator
    generator = make_review_generator(configuration, data_dir)
    from .douyin_session import load_cookie
    cookie = load_cookie(data_dir, configuration.cookie_file)
    if configuration.collector_provider == "browser":
        from .browser_collector import BrowserCollector
        collector = BrowserCollector(cookie, background=configuration.browser_background)
    else:
        collector = F2Collector(cookie)
    return LiveTaskProcessor(
        factory, data_dir, collector, configured_transcriber(configuration),
        generator, generator_factory=lambda: make_review_generator(configuration, data_dir),
    )
