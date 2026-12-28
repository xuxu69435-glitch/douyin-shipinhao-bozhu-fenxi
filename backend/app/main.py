"""Loopback-only FastAPI application; all APIs require per-process token."""

from contextlib import asynccontextmanager
import asyncio
from pathlib import Path
import secrets
import hashlib
import hmac
import time
import uuid

from fastapi import APIRouter, Depends, FastAPI, Header, HTTPException, Query, status
from fastapi.exception_handlers import request_validation_exception_handler
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse
from fastapi.middleware.cors import CORSMiddleware
from sqlalchemy import select
from sqlalchemy.orm import Session

from .database import build_session_factory
from .platform_links import parse_platform_input
from .subtitle_track import TIMED
from .models import CreatorProfile, TaskRecord, TaskVideoRecord, VideoRecord, VideoAnalysis, TranscriptSegment, VisualMaterial, CreatorReport  # registers tables
from . import models  # noqa: F401; registers evidence tables
from .schemas import CreateTask, LocalImport, HealthView, TaskView, VideoView, SegmentView, SubtitleExport
from .worker import Processor, SingleWorker, apply_action, missing_collector, PrerequisiteMissing
from .evidence import segments_for_version, subtitles_text, assert_analysis_integrity, assert_report_integrity
from .reporting import build_creator_report, export_report_markdown, ReportNotReady
from .runtime_settings import (ApiAddressChanged, AsrAddressChanged, RuntimeSettings, load_runtime_settings,
                               public_runtime_settings, save_runtime_settings)
import json
from .chatgpt_plan import ChatGPTPlanBridge, ChatGPTPlanError, make_generator


def create_app(data_dir: Path, token: str, processor: Processor = missing_collector,
               enable_live: bool = False) -> FastAPI:
    if len(token) < 16:
        raise ValueError("Unsafe short backend token")
    factory, engine = build_session_factory(data_dir)
    if processor is missing_collector:
        async def configured_processor(task_id, control):
            from .job_processor import build_opt_in_live_processor
            from .local_processor import run_local_task
            try:
                with factory() as session:
                    record = session.get(TaskRecord, task_id)
                    kind, platform = record.source_kind, record.platform
                configuration = load_runtime_settings(data_dir, include_asr_key=kind != "review")
                if kind == "experiment":
                    from .experiment import run_experiment
                    await run_experiment(task_id, control, factory, data_dir, configuration)
                    return
                if kind == "review":
                    from .chatgpt_plan import make_review_generator
                    from .review import run_review
                    await run_review(task_id, control, factory, make_review_generator(configuration, data_dir))
                    return
                is_local = kind == "local"
                if platform == "douyin" and not is_local and browser_login.active():
                    raise PrerequisiteMissing("DOUYIN_LOGIN_IN_PROGRESS", "请先完成或取消 Edge 登录，再恢复任务")
                if platform == "wxchannels" and yuanbao_login.active():
                    raise PrerequisiteMissing("YUANBAO_LOGIN_IN_PROGRESS", "请先完成或取消元宝登录，再恢复任务")
                if platform == "douyin" and not is_local and not enable_live and not configuration.enable_live:
                    await missing_collector(task_id, control)
                active_processor = (None if is_local else
                                    build_opt_in_live_processor(factory, data_dir, configuration, platform=platform))
            except PrerequisiteMissing:
                raise
            except (OSError, RuntimeError, ValueError) as exc:
                raise PrerequisiteMissing("LIVE_PIPELINE_CONFIG_BLOCKED", str(exc)) from exc
            if is_local:
                await run_local_task(task_id, control, factory, data_dir, configuration)
            else:
                await active_processor(task_id, control)
        processor = configured_processor
    worker = SingleWorker(factory, processor)
    chatgpt = ChatGPTPlanBridge(data_dir)

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        await worker.start()
        try:
            yield
        finally:
            chatgpt.cancel()
            codex.cancel()
            await asyncio.to_thread(browser_login.cancel)
            await asyncio.to_thread(yuanbao_login.cancel)
            await worker.stop()
            engine.dispose()

    app = FastAPI(title="创作者内容分析台", version=HealthView().version, lifespan=lifespan)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=["http://tauri.localhost", "tauri://localhost", "http://localhost:5173", "http://127.0.0.1:5173"],
        allow_credentials=False,
        allow_methods=["GET", "POST"],
        allow_headers=["X-Analyst-Token", "Content-Type"],
    )

    def require_token(x_analyst_token: str | None = Header(default=None)):
        if not x_analyst_token or not secrets.compare_digest(x_analyst_token, token):
            raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="invalid desktop session token")

    api = APIRouter(prefix="/api", dependencies=[Depends(require_token)])
    from .verification import register_verification, measured_report
    register_verification(api, factory)
    from .experiment import register_experiment
    register_experiment(api, factory, worker)

    def task_works(session, ids):
        # A single batch for history. Only expose titles from the same platform.
        work = {}
        rows = session.execute(select(
            TaskVideoRecord.task_id, TaskVideoRecord.status, TaskVideoRecord.phase,
            TaskVideoRecord.result_version, VideoRecord.title,
        ).join(VideoRecord, VideoRecord.id == TaskVideoRecord.video_id)
            .join(TaskRecord, TaskRecord.id == TaskVideoRecord.task_id)
            .where(TaskVideoRecord.task_id.in_(ids), TaskRecord.platform == VideoRecord.platform)
            .order_by(VideoRecord.platform_video_id))
        for row in rows:
            work.setdefault(row.task_id, []).append(row)
        return work

    def task_view(session, task, outputs=None, results=None):
        view = TaskView.model_validate(task)
        creator = session.get(CreatorProfile, (task.platform, task.platform_id)) if task.platform_id and task.source_kind != "local" else None
        name = creator.display_name if creator else None
        if not name and task.platform == "wxchannels" and task.source_kind in {"video", "review"}:
            video = session.scalar(select(VideoRecord).join(TaskVideoRecord).where(TaskVideoRecord.task_id == task.id))
            name = (video.source_metadata or {}).get("author_name") if video else None
        version = None
        if task.source_kind == "review" and task.status == "completed":
            if outputs is not None:
                version = outputs.get(task.id)
            else:
                pinned = session.get(models.ReviewOutput, task.id)
                version = pinned.analysis_version if pinned else None
        if task.status == "running" and task.phase == "model_analysis":
            view.active_model = session.scalar(select(models.AnalysisRun.model_id).join(
                TaskVideoRecord, TaskVideoRecord.video_id == models.AnalysisRun.video_id).where(
                TaskVideoRecord.task_id == task.id, models.AnalysisRun.status == "running").limit(1))
        reused = 0
        if task.source_kind != "experiment":
            items = (results if results is not None else task_works(session, [task.id])).get(task.id, [])
            if task.source_kind != "profile" and len(items) == 1:
                view.work_title = items[0].title or None
            if task.source_kind == "profile" and task.status == "running":
                view.active_works = [{"title": x.title, "phase": x.phase} for x in items if x.status == "running"]
            if task.source_kind != "review" and task.success_count:
                rows = [x for x in items if x.status == "completed"]
                reused = sum(x.phase == "cached" for x in rows)
                if task.source_kind != "profile" and len(rows) == 1:
                    version = rows[0].result_version
        # Also explain failures from earlier builds without disclosing raw provider errors.
        if task.status == "failed" and task.phase == "processing_failed" and task.error_code == "RuntimeError":
            from .codex import ERRORS
            code = session.scalar(select(TaskVideoRecord.error_code).where(
                TaskVideoRecord.task_id == task.id, TaskVideoRecord.status == "failed",
                TaskVideoRecord.error_code.in_(tuple(ERRORS))).limit(1))
            if code:
                view = view.model_copy(update={"error_code": code, "error_message": ERRORS[code]})
        return view.model_copy(update={"creator_name": name, "result_version": version, "reused_count": reused})

    @api.get("/health", response_model=HealthView)
    def health():
        return HealthView()

    @app.exception_handler(RequestValidationError)
    async def sanitized_settings_error(request, exc):
        if request.url.path.rstrip("/") in {"/api/settings", "/api/settings/models", "/api/settings/asr-test"}:
            # Invalid addresses and unexpected fields can contain pasted credentials.
            local_url = any("LOCAL_BASE_URL" in error["loc"] for error in exc.errors())
            detail = ("请填写本机服务的基础地址，如 http://127.0.0.1:11434/v1，不能包含密钥或参数。"
                      if local_url else "配置格式无效，请检查服务地址、模型名称和选项。")
            if any("ASR_BASE_URL" in error["loc"] for error in exc.errors()):
                detail = "请填写 HTTPS 或本机 HTTP 语音服务基础地址，不含密钥、参数或 /audio/transcriptions。"
            return JSONResponse(status_code=422, content={"detail": detail})
        return await request_validation_exception_handler(request, exc)

    @api.get("/settings")
    def get_settings():
        try:
            return public_runtime_settings(data_dir)
        except (ValueError, OSError):
            raise HTTPException(409, "本机配置无法读取，请检查应用数据目录或重新配置")

    @api.post("/settings")
    def update_settings(body: RuntimeSettings):
        if any_running() or browser_login.active() or yuanbao_login.active():
            raise HTTPException(409, "请先暂停或完成正在执行的任务，再修改配置")
        try:
            save_runtime_settings(data_dir, body, preserve_key=body.OPENAI_API_KEY is None,
                                  preserve_asr_key=body.ASR_API_KEY is None)
        except AsrAddressChanged:
            raise HTTPException(409, "语音服务地址已更改，请输入该地址的语音密钥，或清除旧语音密钥后再保存") from None
        except ApiAddressChanged:
            raise HTTPException(409, "API 地址已更改，请输入新地址对应的密钥，或明确清除旧密钥后再保存") from None
        except ValueError:
            raise HTTPException(422, "请检查模型和语音服务配置") from None
        except OSError:
            raise HTTPException(500, "无法保存本机配置")
        return get_settings()

    def any_running():
        with factory() as session:
            return session.scalar(select(TaskRecord.id).where(
                TaskRecord.status.in_(["running", "pausing", "cancelling"])).limit(1)) is not None

    from .browser_login import register_browser_login_routes
    browser_login = register_browser_login_routes(api, data_dir, lambda: any_running() or yuanbao_login.active())
    from .yuanbao_login import register_yuanbao_routes
    yuanbao_login = register_yuanbao_routes(api, data_dir, lambda: any_running() or browser_login.active())
    from .douyin_session import register_session_routes
    register_session_routes(api, data_dir, lambda: any_running() or browser_login.active())
    from .wxchannels_api import register_wxchannels_routes
    register_wxchannels_routes(api, data_dir, lambda: any_running() or yuanbao_login.active())
    from .model_settings import register_model_routes
    codex = register_model_routes(api, data_dir, any_running)
    from .storage import register_storage_routes
    app.state.storage_gate = register_storage_routes(app, api, data_dir,
        lambda: browser_login.active() or yuanbao_login.active() or chatgpt.connecting or codex.status().get("status") == "pending")

    @api.get("/chatgpt/status")
    def chatgpt_status():
        try:
            return chatgpt.status()
        except ChatGPTPlanError as exc:
            return {"status": "disconnected", "sharing": False,
                    "error": {"code": exc.code, "message": str(exc)}}

    @api.post("/chatgpt/sign-in")
    def chatgpt_sign_in():
        if any_running():
            raise HTTPException(409, "请先暂停正在执行的任务，再登录模型账户")
        return chatgpt.sign_in()

    @api.post("/chatgpt/cancel")
    def chatgpt_cancel():
        chatgpt.cancel()
        return chatgpt_status()

    @api.post("/chatgpt/disconnect")
    def chatgpt_disconnect():
        if any_running():
            raise HTTPException(409, "请先暂停正在执行的任务，再断开账户")
        chatgpt.cancel()
        try:
            return chatgpt.call("disconnect")
        except ChatGPTPlanError as exc:
            raise HTTPException(502, str(exc))

    @api.get("/chatgpt/models")
    def chatgpt_models():
        try:
            return chatgpt.call("models")
        except ChatGPTPlanError as exc:
            raise HTTPException(502, str(exc))

    @api.post("/chatgpt/usage")
    def chatgpt_usage():
        import webbrowser
        return {"opened": webbrowser.open("https://chatgpt.com/settings/usage")}

    @api.post("/settings/test")
    async def test_model_connection():
        from types import SimpleNamespace
        import httpx
        from .insights import anchor_insight
        try:
            configuration = load_runtime_settings(data_dir, include_asr_key=False)
        except (ValueError, OSError):
            raise HTTPException(409, "本机配置无法读取，请检查应用数据目录或重新配置") from None
        try:
            generator = make_generator(configuration, data_dir)
            segment = SimpleNamespace(video_id="connection-test", transcript_version="connection-test",
                                      segment_id=0, start_ms=0, end_ms=1000, text="这是一段模型连接测试字幕。")
            draft = await generator.generate([segment])
            anchor_insight(draft, segment.video_id, segment.transcript_version, [segment])
        except httpx.HTTPStatusError as exc:
            if configuration.model_provider == "local":
                raise HTTPException(502, f"本地服务返回 HTTP {exc.response.status_code}，请检查模型 ID、接口兼容性和免密访问设置") from None
            raise HTTPException(502, f"模型服务返回 HTTP {exc.response.status_code}，请检查密钥、模型及接口兼容性")
        except (httpx.HTTPError, TimeoutError):
            if configuration.model_provider == "local":
                raise HTTPException(502, "无法连接本地模型，请确认服务已启动且端口和基础地址正确") from None
            raise HTTPException(502, "无法连接模型服务，请检查 API 地址和网络")
        except (ChatGPTPlanError, PrerequisiteMissing) as exc:
            raise HTTPException(422, str(exc))
        except (ValueError, KeyError, IndexError, TypeError):
            raise HTTPException(422, "模型配置不完整或响应不符合分析所需的 JSON 及证据格式")
        return {"ok": True, "model": generator.model, "message": "示例字幕连接和结构化证据校验通过。尚未测试画面或真实视频。"}

    @api.get("/diagnostics")
    def diagnostics():
        import os
        import importlib.metadata
        import shutil
        from .media import media_executable
        packages = {}
        for distribution in ("f2", "faster-whisper"):
            try:
                packages[distribution] = importlib.metadata.version(distribution)
            except importlib.metadata.PackageNotFoundError:
                packages[distribution] = None
        return {"process_id": os.getpid(), "platform": "windows" if os.name == "nt" else "linux",
                "ffmpeg": bool(shutil.which(media_executable("ffmpeg"))),
                "ffprobe": bool(shutil.which(media_executable("ffprobe"))),
                "packages": packages, "data_dir": str(data_dir), "agent_enabled": False}

    @api.post("/shutdown")
    def shutdown():
        callback = getattr(app.state, "request_shutdown", None)
        if callback:
            callback()
        return {"ok": True}

    @api.get("/diagnostics/asr")
    def check_asr_libraries():
        try:
            from faster_whisper import WhisperModel  # imports native libraries, never loads weights
            import ctranslate2
            import onnxruntime
        except (ImportError, OSError):
            raise HTTPException(503, "语音组件或其本机运行库无法加载，请检查安装完整性")
        return {"available": WhisperModel is not None, "weights_loaded": False,
                "ctranslate2": ctranslate2.__version__, "onnxruntime": onnxruntime.__version__}

    from .collection_probe import ProbeInput

    @api.post("/diagnostics/douyin")
    def check_douyin(body: ProbeInput):
        from .collection_probe import run_isolated_probe
        if any_running():
            raise HTTPException(409, "请先暂停正在执行的任务，再检测采集")
        if browser_login.active():
            raise HTTPException(409, "请先完成或取消 Edge 登录，再检测采集")
        configuration = load_runtime_settings(data_dir, include_api_key=False)
        from .douyin_session import load_cookie
        try:
            cookie = load_cookie(data_dir, configuration.cookie_file) if configuration.enable_live else None
        except ValueError as exc:
            raise HTTPException(422, str(exc))
        result = run_isolated_probe(body.input_text, configuration.enable_live,
                                    configuration.cookie_file, data_dir / "scratch", cookie=cookie,
                                    collector_provider=configuration.collector_provider,
                                    browser_background=configuration.browser_background,
                                    timeout=125 if configuration.collector_provider == "browser" else 45)
        directory = data_dir / "diagnostics"
        directory.mkdir(parents=True, exist_ok=True)
        (directory / "douyin-latest.json").write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf8")
        return result

    @api.get("/diagnostics/douyin/export")
    def export_douyin_check():
        path = data_dir / "diagnostics" / "douyin-latest.json"
        if not path.is_file():
            raise HTTPException(404, "请先运行一次采集检测")
        return {"filename": "douyin-collection-check.json", "content": path.read_text(encoding="utf8")}

    @api.get("/videos/{video_id}/runs")
    def video_runs(video_id: str):
        from .models import AnalysisRun
        with factory() as session:
            rows = session.scalars(select(AnalysisRun).where(AnalysisRun.video_id == video_id)
                                   .order_by(AnalysisRun.created_at.desc()).limit(100))
            return [{"id": row.id, "analysis_version": row.analysis_version,
                     "model_id": row.model_id, "provenance": row.provenance,
                     "status": row.status, "error_code": row.error_code,
                     "metrics": row.metrics, "created_at": row.created_at.isoformat()} for row in rows]

    @api.post("/local-videos", response_model=TaskView, status_code=201)
    def create_local_task(body: LocalImport):
        from .local_processor import import_local_video
        caption = body.caption.strip()
        if len(caption) > 2000:
            raise HTTPException(422, "发布文案最多2000字")
        try:
            imported, fingerprint = import_local_video(Path(body.path), data_dir)
        except (ValueError, OSError) as exc:
            raise HTTPException(422, str(exc)) from exc
        with factory.begin() as session:
            task = TaskRecord(input_text=str(imported), source_url=Path(body.path).name, force_reanalyze=body.force_reanalyze,
                              source_kind="local", platform="local", platform_id=fingerprint, max_videos=1)
            session.add(task)
            session.flush()
            if caption:
                session.add(models.LocalBrief(task_id=task.id, caption=caption))
            result = task_view(session, task)
        worker.enqueue(result.id)
        return result

    @api.post("/saved-source")
    def saved_source(body: CreateTask):
        """Read-only. Never resolve a link remotely or match an author by nickname."""
        try:
            target = parse_platform_input(body.input_text)
        except ValueError:
            return None
        with factory() as session:
            if target.kind == "profile":
                task = session.scalar(select(TaskRecord).where(
                    TaskRecord.platform == target.platform, TaskRecord.source_kind == "profile",
                    TaskRecord.platform_id == target.platform_id, TaskRecord.status == "completed",
                    TaskRecord.success_count > 0).order_by(TaskRecord.created_at.desc()).limit(1))
                if not task:
                    return None
                view = task_view(session, task)
                return {"platform": target.platform, "kind": "profile", "task_id": task.id,
                        "title": view.creator_name or "博主作品", "count": task.success_count}
            match = (VideoRecord.platform_video_id == target.platform_id if target.platform_id
                     else VideoRecord.source_url == target.url)
            found = session.execute(select(VideoRecord, VideoAnalysis).join(
                VideoAnalysis, VideoAnalysis.video_id == VideoRecord.id).where(
                    VideoRecord.platform == target.platform, match,
                    VideoAnalysis.result["provenance"].as_string() == "real_model"
                ).order_by(VideoAnalysis.created_at.desc()).limit(1)).first()
            if not found:
                return None
            video, analysis = found
            return {"platform": target.platform, "kind": "video", "video_id": video.id,
                    "title": video.title or "已收录作品", "version": analysis.analysis_version,
                    "frames": analysis.result.get("visual_sample_count") or 0}

    @api.post("/tasks", response_model=TaskView, status_code=status.HTTP_201_CREATED)
    def create_task(body: CreateTask):
        try:
            target = parse_platform_input(body.input_text)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        limit = 1 if target.kind == "video" else body.max_videos
        with factory.begin() as session:
            task = TaskRecord(
                input_text=body.input_text, force_reanalyze=body.force_reanalyze,
                source_url=target.url,
                source_kind=target.kind,
                platform=target.platform,
                platform_id=target.platform_id,
                max_videos=limit,
            )
            session.add(task)
            session.flush()
            result = task_view(session, task)
        worker.enqueue(result.id)
        return result

    @api.get("/tasks", response_model=list[TaskView])
    def list_tasks():
        with factory() as session:
            recent = session.scalars(select(TaskRecord).where(TaskRecord.source_kind != "experiment").order_by(TaskRecord.created_at.desc()).limit(200)).all()
            ids = [t.id for t in recent if t.source_kind == "review"]
            outputs = {o.task_id: o.analysis_version for o in session.scalars(select(
                models.ReviewOutput).where(models.ReviewOutput.task_id.in_(ids)))} if ids else {}
            results = task_works(session, [t.id for t in recent])
            return [task_view(session, x, outputs, results) for x in recent]

    @api.get("/tasks/{task_id}", response_model=TaskView)
    def get_task(task_id: str):
        with factory() as session:
            task = session.get(TaskRecord, task_id)
            if task is None:
                raise HTTPException(status_code=404, detail="task not found")
            return task_view(session, task)

    @api.get("/tasks/{task_id}/progress")
    async def task_progress(task_id: str, after: int = Query(0, ge=0),
                            wait_ms: int = Query(0, ge=0, le=15_000)):
        # Release the SQLite connection before a long poll.
        with factory() as session:
            if session.get(TaskRecord, task_id) is None:
                raise HTTPException(status_code=404, detail="task not found")
        payload = await worker.progress.read(task_id, after, wait_ms)
        return JSONResponse(payload, headers={"Cache-Control": "no-store"})

    @api.post("/tasks/{task_id}/{action}", response_model=TaskView)
    def change_task(task_id: str, action: str):
        if action not in {"pause", "resume", "cancel"}:
            raise HTTPException(status_code=404, detail="action not found")
        try:
            task = apply_action(factory, task_id, action)
        except ValueError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        if task is None:
            raise HTTPException(status_code=404, detail="task not found")
        if action == "resume":
            worker.enqueue(task.id)
        with factory() as session:
            return task_view(session, task)

    @api.get("/tasks/{task_id}/videos", response_model=list[VideoView])
    def task_videos(task_id: str):
        with factory() as session:
            if session.get(TaskRecord, task_id) is None:
                raise HTTPException(status_code=404, detail="task not found")
            rows = session.scalars(select(VideoRecord).join(
                TaskVideoRecord, TaskVideoRecord.video_id == VideoRecord.id
            ).where(TaskVideoRecord.task_id == task_id).limit(100)).all()
            return [VideoView.model_validate(x) for x in rows]

    @api.get("/videos", response_model=list[VideoView])
    def list_videos():
        with factory() as session:
            rows = session.scalars(select(VideoRecord).order_by(VideoRecord.id).limit(200)).all()
            return [VideoView.model_validate(x) for x in rows]

    @api.get("/library/{platform}/{page}", response_model=list[VideoView])
    def library_page(platform: str, page: int):
        if page < 0 or page > 100000 or platform not in {"local", "douyin", "wxchannels"}:
            raise HTTPException(422, "作品页参数错误")
        with factory() as session:
            rows = session.scalars(select(VideoRecord).filter_by(platform=platform)
                                   .order_by(VideoRecord.id).offset(page * 100).limit(100))
            return [VideoView.model_validate(row) for row in rows]

    @api.get("/videos/{video_id}")
    def video_detail(video_id: str):
        with factory() as session:
            video = session.get(VideoRecord, video_id)
            if video is None:
                raise HTTPException(status_code=404, detail="video not found")
            analyses = list(session.scalars(select(VideoAnalysis).where(
                VideoAnalysis.video_id == video_id
            ).order_by(VideoAnalysis.created_at.desc())))
            versions = list(session.scalars(select(TranscriptSegment.transcript_version).where(
                TranscriptSegment.video_id == video_id
            ).distinct()))
            versions += list(session.scalars(select(VisualMaterial.transcript_version).where(
                VisualMaterial.video_id == video_id).distinct()))
            return {
                "video": VideoView.model_validate(video),
                "transcript_versions": versions,
                "analyses": [{"analysis_version": x.analysis_version,
                              "transcript_version": x.transcript_version,
                              "model_id": x.model_id,
                              "created_at": x.created_at.isoformat()} for x in analyses],
            }

    @api.get("/videos/{video_id}/transcripts/{version}", response_model=list[SegmentView])
    def video_transcript(video_id: str, version: str):
        with factory() as session:
            if session.get(VideoRecord, video_id) is None:
                raise HTTPException(status_code=404, detail="video not found")
            rows = segments_for_version(session, video_id, version)
            if not rows:
                raise HTTPException(status_code=404, detail="transcript version not found")
            return [SegmentView.model_validate(x) for x in rows]

    @api.get("/videos/{video_id}/subtitles/{version}/{fmt}", response_model=SubtitleExport)
    def video_subtitle_export(video_id: str, version: str, fmt: str):
        if fmt not in {"srt", "vtt"}:
            raise HTTPException(status_code=404, detail="unsupported subtitle format")
        with factory() as session:
            if session.get(VideoRecord, video_id) is None:
                raise HTTPException(status_code=404, detail="video not found")
            rows = segments_for_version(session, video_id, version)
            if not rows:
                raise HTTPException(status_code=404, detail="transcript version not found")
            rows = [item for item in rows if getattr(item, "source_kind", "asr") in TIMED]
            if not rows:
                raise HTTPException(status_code=409, detail="画面或文案证据不是语音字幕，不提供 SRT/VTT")
            analysis = session.scalar(select(VideoAnalysis).where(VideoAnalysis.video_id == video_id,
                VideoAnalysis.transcript_version == version).order_by(VideoAnalysis.created_at.desc()))
            if analysis and analysis.result.get("has_effective_speech"):
                original = segments_for_version(session, video_id, analysis.result["source_transcript_version"])
                if sorted((x.start_ms, x.end_ms, x.text, x.source_kind) for x in rows) != sorted(
                        (x.start_ms, x.end_ms, x.text, x.source_kind) for x in original):
                    raise HTTPException(status_code=409, detail="联合材料与原始ASR不一致，未导出")
                rows = original
            return SubtitleExport(
                filename=f"{video_id}-{version}.{fmt}",
                content=subtitles_text(rows, fmt), format=fmt,
            )

    @api.get("/videos/{video_id}/analyses/{version}")
    def video_analysis(video_id: str, version: str):
        with factory() as session:
            row = session.scalar(select(VideoAnalysis).where(
                VideoAnalysis.video_id == video_id, VideoAnalysis.analysis_version == version,
            ))
            if row is None:
                raise HTTPException(status_code=404, detail="analysis version not found")
            try:
                assert_analysis_integrity(session, row)
            except ValueError as exc:
                raise HTTPException(status_code=409, detail=str(exc)) from exc
            return row.result

    @api.post("/videos/{video_id}/analyses/{version}/review", response_model=TaskView, status_code=201)
    async def queue_review(video_id: str, version: str):
        with factory.begin() as session:
            video = session.get(VideoRecord, video_id)
            analysis = session.scalar(select(VideoAnalysis).where(
                VideoAnalysis.video_id == video_id, VideoAnalysis.analysis_version == version))
            if video is None or analysis is None or analysis.result.get("provenance") != "real_model":
                raise HTTPException(404, "找不到能用于复盘的历史分析")
            existing = session.scalar(select(TaskRecord).where(TaskRecord.source_kind == "review",
                TaskRecord.platform_id == video_id, TaskRecord.input_text == version,
                TaskRecord.status.in_(("queued", "running", "pausing", "paused", "blocked", "cancelling"))).limit(1))
            if existing:
                return task_view(session, existing)
            task = TaskRecord(source_kind="review", platform=video.platform, platform_id=video.id,
                input_text=version, source_url=video.source_url, max_videos=1, phase="propagation_review")
            session.add(task)
            session.flush()
            session.add(TaskVideoRecord(task_id=task.id, video_id=video.id))
            result = task_view(session, task)
        worker.enqueue(result.id)
        return result

    @api.get("/videos/{video_id}/evidence/{version}/{segment_id}", response_model=SegmentView)
    def source_evidence(video_id: str, version: str, segment_id: int):
        with factory() as session:
            row = next((item for item in segments_for_version(session, video_id, version)
                        if item.segment_id == segment_id), None)
            if row is None:
                raise HTTPException(status_code=404, detail="evidence segment not found")
            return SegmentView.model_validate(row)

    @api.get("/videos/{video_id}/analyses/{version}/export/{fmt}")
    def export_video_analysis(video_id: str, version: str, fmt: str):
        if fmt not in {"md", "json"}:
            raise HTTPException(404, "unsupported export")
        from .video_report import export_single_video
        with factory() as session:
            row = session.scalar(select(VideoAnalysis).where(VideoAnalysis.video_id == video_id,
                VideoAnalysis.analysis_version == version))
            if row is None:
                raise HTTPException(404, "analysis version not found")
            try:
                return export_single_video(session, row, fmt)
            except ValueError as exc:
                raise HTTPException(409, str(exc)) from None

    @api.post("/tasks/{task_id}/reports/build")
    def build_report(task_id: str):
        try:
            with factory.begin() as session:
                report = build_creator_report(session, task_id)
                return {"id": report.id, "task_id": task_id,
                        "report_version": report.report_version,
                        "evidence_version": report.evidence_version}
        except (ReportNotReady, ValueError) as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc

    @api.get("/tasks/{task_id}/reports")
    def list_reports(task_id: str):
        with factory() as session:
            if session.get(TaskRecord, task_id) is None:
                raise HTTPException(status_code=404, detail="task not found")
            rows = session.scalars(select(CreatorReport).where(
                CreatorReport.task_id == task_id
            ).order_by(CreatorReport.created_at.desc())).all()
            return [{"id": x.id, "task_id": task_id,
                     "report_version": x.report_version,
                     "evidence_version": x.evidence_version,
                     "created_at": x.created_at.isoformat()} for x in rows]

    @api.get("/reports/{report_id}")
    def get_report(report_id: str):
        with factory() as session:
            row = session.get(CreatorReport, report_id)
            if row is None:
                raise HTTPException(status_code=404, detail="report not found")
            try:
                assert_report_integrity(session, row.result)
            except ValueError as exc:
                raise HTTPException(status_code=409, detail=str(exc)) from exc
            return measured_report(session, row.result)

    @api.get("/reports/{report_id}/export/{fmt}")
    def export_report(report_id: str, fmt: str):
        if fmt not in {"json", "md"}:
            raise HTTPException(status_code=404, detail="unsupported export")
        with factory() as session:
            row = session.get(CreatorReport, report_id)
            if row is None:
                raise HTTPException(status_code=404, detail="report not found")
            try:
                assert_report_integrity(session, row.result)
            except ValueError as exc:
                raise HTTPException(status_code=409, detail=str(exc)) from exc
            result = measured_report(session, row.result)
            content = (json.dumps(result, ensure_ascii=False, indent=2)
                       if fmt == "json" else export_report_markdown(result))
            return {"filename": f"report-{row.task_id}-{row.report_version}.{fmt}",
                    "format": fmt, "content": content}

    @app.get("/media/{video_id}")
    def play_media(video_id: str, expires: int = Query(...), signature: str = Query(...)):
        # HTML5 video cannot send custom auth headers. Grant playback through a
        # short-lived per-video HMAC signed by Rust; never include the master token
        # in a URL or reveal arbitrary filesystem paths to the renderer.
        try:
            uuid.UUID(video_id)
        except ValueError:
            raise HTTPException(status_code=404, detail="invalid video ID")
        now = int(time.time())
        if expires < now or expires > now + 600:
            raise HTTPException(status_code=403, detail="media ticket expired")
        expected = hmac.new(token.encode(), f"{video_id}:{expires}".encode(), hashlib.sha256).hexdigest()
        if not hmac.compare_digest(expected, signature):
            raise HTTPException(status_code=403, detail="invalid media ticket")
        with factory() as session:
            video = session.get(VideoRecord, video_id)
            if not video or not video.media_path:
                material = session.get(VisualMaterial, video_id)
                if material and material.asset_path:
                    from .evidence import verify_material
                    try:
                        verify_material(material)
                    except ValueError as exc:
                        raise HTTPException(status_code=409, detail=str(exc)) from exc
                    return FileResponse(material.asset_path, media_type="image/jpeg")
                raise HTTPException(status_code=404, detail="video media unavailable")
            path = Path(video.media_path)
            if not path.is_file() or path.stat().st_size == 0:
                raise HTTPException(status_code=404, detail="media file unavailable")
            return FileResponse(path, media_type="video/mp4")

    app.include_router(api)
    app.state.worker = worker
    app.state.session_factory = factory
    return app
