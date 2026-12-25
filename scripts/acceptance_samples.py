"""Opt-in supplied-sample acceptance; one worker, Codex quota, isolated data."""

import argparse
import asyncio
import json
import os
from pathlib import Path
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))
from sqlalchemy import select
from app.browser_collector import BrowserCollector
from app.chatgpt_plan import make_generator
from app.codex import CodexClient
from app.collection_probe import run_isolated_probe
from app.database import build_session_factory
from app.douyin_session import load_cookie
from app.evidence import assert_analysis_integrity, assert_report_integrity, segments_for_version, subtitles_text
from app.job_processor import LiveTaskProcessor
from app.links import parse_douyin_input
from app.models import AnalysisRun, CreatorReport, TaskRecord, TaskVideoRecord, VideoAnalysis, VideoRecord
from app.reporting import export_report_markdown
from app.runtime_settings import load_runtime_settings
from app.transcription import FasterWhisperTranscriber
from app.worker import SingleWorker, apply_action


def write(path, result):
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf8")
    temporary.replace(path)


async def analysis(args, cases, cookie, config):
    config = config.model_copy(update={"model_provider": "codex", "CODEX_MODEL": args.model,
                                      "CODEX_REASONING_EFFORT": args.effort})
    if not CodexClient(args.config_dir).status().get("sharing"):
        raise ValueError("请先完成本软件的 Codex 设备码授权")
    factory, engine = build_session_factory(args.data_dir)
    worker = SingleWorker(factory, LiveTaskProcessor(factory, args.data_dir,
        BrowserCollector(cookie, background=True), FasterWhisperTranscriber(config.whisper_model),
        make_generator(config, args.config_dir)))
    # Keep completed cases reusable across an interrupted acceptance session.
    state_path = args.data_dir / "case-tasks.json"
    mapping = json.loads(state_path.read_text(encoding="utf8")) if state_path.exists() else {}
    try:
        await worker.start()
        for case in cases:
            with factory.begin() as session:
                task = session.get(TaskRecord, mapping[case["id"]]) if case["id"] in mapping else None
                if task and args.upgrade_joint and task.status == "completed":
                    ids = list(session.scalars(select(TaskVideoRecord.video_id).where(TaskVideoRecord.task_id == task.id)))
                    latest = [session.scalar(select(VideoAnalysis).where(VideoAnalysis.video_id == identity)
                        .order_by(VideoAnalysis.created_at.desc())) for identity in ids]
                    if not latest or any(row is None or row.result.get("analysis_policy") != "joint-prompt-v1" for row in latest):
                        task = None  # Preserve older tasks; regenerate through current stage caches.
                if task and args.retry_visual and task.status == "completed" and task.no_speech_count:
                    task = None  # Preserve the previous completed task; reuse stage caches in a new run.
                if task is None:
                    link = parse_douyin_input(case["input"])
                    task = TaskRecord(input_text=case["input"], source_url=link.url, source_kind=link.kind,
                                      platform_id=link.platform_id, max_videos=10, status="paused")
                    session.add(task); session.flush()
                    mapping[case["id"]] = task.id
                task_id, initial = task.id, task.status
            write(state_path, mapping)
            if initial in {"paused", "failed", "blocked"}:
                apply_action(factory, task_id, "resume")
                worker.enqueue(task_id)
            previous = None
            while True:
                with factory() as session:
                    task = session.get(TaskRecord, task_id)
                    current = {"case": case["id"], "status": task.status, "phase": task.phase,
                               "success": task.success_count, "failed": task.failure_count,
                               "no_speech": task.no_speech_count}
                if current != previous:
                    print(json.dumps(current), flush=True); previous = current
                if current["status"] in {"completed", "failed", "blocked", "paused", "cancelled"}:
                    break
                await asyncio.sleep(2)
            exports = args.data_dir / "exports" / case["id"]
            exports.mkdir(parents=True, exist_ok=True)
            with factory() as session:
                task = session.get(TaskRecord, task_id)
                linked = session.execute(select(VideoRecord, TaskVideoRecord).join(TaskVideoRecord,
                    TaskVideoRecord.video_id == VideoRecord.id).where(TaskVideoRecord.task_id == task_id)).all()
                videos = []
                for video, assoc in linked:
                    item = {"platform_video_id": video.platform_video_id, "status": assoc.status,
                            "phase": assoc.phase, "error_code": assoc.error_code, "error_message": assoc.error_message}
                    if assoc.status == "completed":
                        row = session.scalar(select(VideoAnalysis).where(VideoAnalysis.video_id == video.id)
                                             .order_by(VideoAnalysis.created_at.desc()))
                        assert_analysis_integrity(session, row)
                        parts = segments_for_version(session, video.id, row.transcript_version)
                        spoken = [part for part in parts if getattr(part, "source_kind", "asr") == "asr"]
                        if spoken:
                            for fmt in ("srt", "vtt"):
                                (exports / f"{video.platform_video_id}.{fmt}").write_text(subtitles_text(spoken, fmt), encoding="utf8")
                        item.update(segment_count=len(parts), evidence_revalidated=True,
                                    analysis_basis=row.result.get("analysis_basis", "speech"),
                                    sampling=row.result.get("sampling", {}),
                                    visual_observations=len(row.result.get("visual_observations", [])),
                                    transcript_version=row.transcript_version, analysis_version=row.analysis_version)
                    videos.append(item)
                report = session.scalar(select(CreatorReport).where(CreatorReport.task_id == task_id)
                                        .order_by(CreatorReport.created_at.desc()))
                if report:
                    assert_report_integrity(session, report.result)
                    write(exports / "report.json", report.result)
                    (exports / "report.md").write_text(export_report_markdown(report.result), encoding="utf8")
                ids = [video.id for video, _ in linked]
                runs = list(session.scalars(select(AnalysisRun).where(AnalysisRun.video_id.in_(ids)))) if ids else []
                result = {"test_type": "REAL_SUPPLIED_SAMPLE_CODEX_ANALYSIS", "case": case["id"],
                    "expected_kind": case["kind"], "resolved_kind": task.source_kind,
                    "status": task.status, "phase": task.phase, "success": task.success_count,
                    "failed": task.failure_count, "no_speech": task.no_speech_count,
                    "stop_reason": task.stop_reason, "error_code": task.error_code,
                    "error_message": task.error_message, "videos": videos, "report_saved": bool(report),
                    "model_provider": "codex_plan", "model": args.model, "effort": args.effort,
                    "api_key_loaded": False, "api_key_used": False,
                    "model_requests_all_runs": sum(r.metrics.get("requests", 0) for r in runs),
                    "analysis_runs": [{"status": r.status, "error_code": r.error_code, "metrics": r.metrics} for r in runs]}
                result["passed"] = (task.status == "completed" and task.failure_count == 0
                    and task.source_kind == case["kind"] and bool(task.success_count or task.no_speech_count)
                    and (case["kind"] != "profile" or task.stop_reason in {"end_of_list", "limit_reached"})
                    and (case["kind"] != "profile" or not task.success_count or report is not None))
            write(args.output_dir / f"{case['id']}-analysis.json", result)
            print(json.dumps({"case": case["id"], "passed": result["passed"]}), flush=True)
            if result["error_code"] == "MODEL_RATE_LIMITED":
                print("MODEL_RATE_LIMITED: saved materials and stopped this batch", flush=True)
                break
    finally:
        await worker.stop()
        engine.dispose()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("manifest", type=Path)
    parser.add_argument("--phase", choices=("collection", "analysis"), required=True)
    parser.add_argument("--config-dir", type=Path, default=Path(os.environ["LOCALAPPDATA"]) / "com.douyinanalyst.desktop")
    parser.add_argument("--data-dir", type=Path, required=True)
    parser.add_argument("--output-dir", type=Path, required=True)
    parser.add_argument("--model")
    parser.add_argument("--effort", default="provider_default", choices=("provider_default", "minimal", "low", "medium", "high", "xhigh"))
    parser.add_argument("--case", action="append", dest="case_ids")
    parser.add_argument("--retry-visual", action="store_true", help="new task for completed cases which had no-speech items")
    parser.add_argument("--upgrade-joint", action="store_true", help="preserve previous tasks and upgrade older analyses to joint policy")
    args = parser.parse_args()
    if args.data_dir.resolve() == args.config_dir.resolve():
        parser.error("Use an isolated data directory")
    config = load_runtime_settings(args.config_dir, include_api_key=False)
    if not config.enable_live or config.collector_provider != "browser":
        parser.error("Enable browser collection in application settings first")
    if args.phase == "analysis" and not args.model:
        parser.error("Select an actual authorized Codex model with --model")
    cases = json.loads(args.manifest.read_text(encoding="utf8"))
    cases = [case for case in cases if not args.case_ids or case["id"] in args.case_ids]
    cookie = load_cookie(args.config_dir, config.cookie_file)
    if args.phase == "analysis":
        asyncio.run(analysis(args, cases, cookie, config))
    else:
        for case in cases:
            started = time.monotonic()
            result = run_isolated_probe(case["input"], True, "", args.data_dir / "probe-scratch", timeout=125,
                cookie=cookie, collector_provider="browser", browser_background=True)
            result.update(case=case["id"], expected_kind=case["kind"], elapsed_seconds=round(time.monotonic()-started, 2))
            result["passed"] = result["complete"] and result.get("source_kind") == case["kind"]
            write(args.output_dir / f"{case['id']}-collection.json", result)
            print(json.dumps({"case": case["id"], "passed": result["passed"], "error": result.get("error_code")}), flush=True)


if __name__ == "__main__":
    main()
