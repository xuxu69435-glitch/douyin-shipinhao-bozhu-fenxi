"""Reanalyze an exact saved material version on the regular worker."""
import asyncio

from sqlalchemy import select

from .evidence import assert_analysis_integrity, segments_for_version
from .insights import anchor_insight, insight_policy
from .models import ReviewOutput, AnalysisRun, TaskRecord, TaskVideoRecord, VideoAnalysis
from .pipeline import version_key
from .worker import PrerequisiteMissing, TaskCancelled, TaskPaused
from .live_progress import bind_video, emit


async def run_review(task_id, control, factory, generator):
    await control.checkpoint()
    with factory.begin() as session:
        task = session.get(TaskRecord, task_id)
        source = session.scalar(select(VideoAnalysis).where(
            VideoAnalysis.video_id == task.platform_id, VideoAnalysis.analysis_version == task.input_text))
        assoc = session.scalar(select(TaskVideoRecord).where(TaskVideoRecord.task_id == task_id))
        if assoc is None or source is None or source.result.get("provenance") != "real_model" or source.video_id != assoc.video_id:
            raise PrerequisiteMissing("REVIEW_SOURCE_UNAVAILABLE", "找不到该作品的真实历史分析")
        assert_analysis_integrity(session, source)
        video_id, material_version = source.video_id, source.transcript_version
        bind_video(video_id, "")
        emit("status", "正在读取已保存的字幕和画面")
        materials = segments_for_version(session, video_id, material_version)
        if not materials:
            raise PrerequisiteMissing("REVIEW_SOURCE_UNAVAILABLE", "该版本没有可用的本机材料")
        visual = any(getattr(item, "asset_path", None) for item in materials)
        if visual and not generator.supports_visual:
            raise PrerequisiteMissing("REVIEW_VISUAL_MODEL_REQUIRED", "请切换至支持图片的模型，再恢复复盘任务")
        policy = insight_policy(generator, visual)
        version = version_key("llm", material_version, generator.cache_identity, policy, "real_model")
        cached = session.scalar(select(VideoAnalysis).where(
            VideoAnalysis.video_id == video_id, VideoAnalysis.analysis_version == version))
        assoc_id = assoc.id
        if cached is not None:
            assert_analysis_integrity(session, cached)
            emit("status", "已核对并复用现有复盘")
            session.merge(ReviewOutput(task_id=task_id, analysis_version=version))
            finish(task, assoc, "cached_review")
            return
        task.phase = assoc.phase = "propagation_review"
        assoc.status = "running"
        run = AnalysisRun(video_id=video_id, analysis_version=version, model_id=generator.model, provenance="real_model")
        session.add(run)
        session.flush()
        run_id = run.id
        context = {key: source.result[key] for key in (
            "analysis_basis", "has_effective_speech", "source_transcript_version", "source_asr_models",
            "source_media_sha256", "sampling", "visual_sample_count", "visual_source_kind", "visual_scope")
            if key in source.result}
        context["modalities"] = sorted({getattr(m, "source_kind", "asr") for m in materials})
    try:
        draft = (await generator.generate_visual(materials, checkpoint=control.checkpoint)
                 if visual else await generator.generate(materials))
        await control.checkpoint()
        with factory.begin() as session:
            session.get(TaskRecord, task_id).phase = "verify_evidence"
        result = anchor_insight(draft, video_id, material_version, materials).model_dump(mode="json")
        if not result["propagation"]:
            raise ValueError("模型没有返回传播复盘")
        with factory.begin() as session:
            row = VideoAnalysis(video_id=video_id, transcript_version=material_version, analysis_version=version,
                model_id=generator.model, result={**result, **context, "analysis_policy": policy})
            assert_analysis_integrity(session, row)
            session.add(row)
            run = session.get(AnalysisRun, run_id)
            run.status, run.metrics = "completed", generator.last_run
            session.merge(ReviewOutput(task_id=task_id, analysis_version=version))
            finish(session.get(TaskRecord, task_id), session.get(TaskVideoRecord, assoc_id), "saved_materials_reviewed")
    except (Exception, asyncio.CancelledError) as exc:
        with factory.begin() as session:
            run = session.get(AnalysisRun, run_id)
            interrupted = isinstance(exc, (TaskPaused, TaskCancelled, asyncio.CancelledError))
            run.status = "interrupted" if interrupted else "failed"
            run.error_code = str(getattr(exc, "code", type(exc).__name__))[:100]
            run.metrics = generator.last_run
            assoc = session.get(TaskVideoRecord, assoc_id)
            assoc.status = "queued" if interrupted else ("blocked" if run.error_code == "rate_limited" else "failed")
            assoc.error_code = run.error_code
            session.get(TaskRecord, task_id).failure_count = int(assoc.status == "failed")
        if getattr(exc, "code", None) == "rate_limited":
            raise PrerequisiteMissing("MODEL_RATE_LIMITED", "模型额度或速率受限，已有材料和分析保留，可恢复复盘") from None
        if isinstance(exc, (TaskPaused, TaskCancelled, asyncio.CancelledError)):
            raise
        raise RuntimeError("传播复盘未完成，已保留原分析。请检查模型连接或任务记录。") from None


def finish(task, assoc, reason):
    assoc.status, assoc.phase, assoc.error_code = "completed", "analysis", None
    task.phase, task.stop_reason = "finished", reason
    task.success_count, task.failure_count = 1, 0
