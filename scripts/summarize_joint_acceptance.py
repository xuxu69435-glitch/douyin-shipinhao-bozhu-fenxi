"""Read-only audit of current-policy sample coverage and incremental model usage."""

import argparse
from collections import Counter
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import sqlite3
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import NullPool
from app.models import TaskRecord, TaskVideoRecord, VideoRecord, VideoAnalysis, AnalysisRun, CreatorReport, TranscriptSegment
from app.evidence import assert_analysis_integrity, assert_report_integrity, segments_for_version


def audit(args):
    manifest = json.loads(args.manifest.read_text(encoding="utf8"))
    mapping = json.loads((args.data_dir / "case-tasks.json").read_text(encoding="utf8"))
    with sqlite3.connect(args.baseline.resolve().as_uri() + "?mode=ro", uri=True) as old:
        baseline_runs = {row[0] for row in old.execute("select id from analysis_runs")}
    path = (args.data_dir / "analyst.sqlite3").resolve()
    engine = create_engine("sqlite://", creator=lambda: sqlite3.connect(path.as_uri() + "?mode=ro", uri=True), poolclass=NullPool)
    factory = sessionmaker(engine, expire_on_commit=False)
    try:
        with factory() as session:
            cases = []; selected = {}; reports = {}; authors = set()
            for case in manifest:
                task = session.get(TaskRecord, mapping[case["id"]]) if case["id"] in mapping else None
                item = {"case": case["id"], "kind": case["kind"], "status": task.status if task else "not_started",
                        "success": task.success_count if task else 0, "failed": task.failure_count if task else 0,
                        "passed": False, "current_policy_works": 0}
                if task:
                    linked = session.execute(select(VideoRecord, TaskVideoRecord).join(TaskVideoRecord,
                        TaskVideoRecord.video_id == VideoRecord.id).where(TaskVideoRecord.task_id == task.id)).all()
                    creator_ids = {video.author_platform_id for video, _ in linked}
                    authors.update(creator_ids)
                    item.update(stop_reason=task.stop_reason, creator_ids=sorted(creator_ids))
                    for video, assoc in linked:
                        analysis = session.scalar(select(VideoAnalysis).where(VideoAnalysis.video_id == video.id)
                            .order_by(VideoAnalysis.created_at.desc()))
                        if assoc.status == "completed" and analysis and analysis.result.get("analysis_policy") == "joint-prompt-v1":
                            item["current_policy_works"] += 1
                            selected[video.id] = (video, analysis)
                    report = session.scalar(select(CreatorReport).where(CreatorReport.task_id == task.id)
                        .order_by(CreatorReport.created_at.desc()))
                    item["passed"] = (task.status == "completed" and task.failure_count == task.no_speech_count == 0
                        and bool(linked) and item["current_policy_works"] == len(linked)
                        and task.source_kind == case["kind"] and len(creator_ids) == 1
                        and (case["kind"] != "profile" or (report is not None and task.stop_reason in {"limit_reached", "end_of_list"})))
                    if case["kind"] == "profile" and item["passed"]:
                        reports[case["id"]] = report
                cases.append(item)
            frame_count = image_count = asr_count = refs = report_refs = 0
            bases = Counter(); categories = Counter(); max_gap = 0
            for video, analysis in selected.values():
                result = analysis.result
                if args.verify:
                    assert_analysis_integrity(session, analysis)
                materials = segments_for_version(session, video.id, analysis.transcript_version)
                frame_count += sum(getattr(row, "source_kind", "asr") == "frame" for row in materials)
                image_count += sum(getattr(row, "source_kind", "asr") == "image" for row in materials)
                asr_count += sum(getattr(row, "source_kind", "asr") == "asr" for row in materials)
                bases[result["analysis_basis"]] += 1
                max_gap = max(max_gap, result.get("sampling", {}).get("base_max_gap_ms", 0))
                refs += len(result["summary_evidence"])
                for key in ("key_claims", "explicitly_stated_preferences", "discussed_entities", "visual_observations"):
                    for row in result.get(key, []):
                        refs += len(row["evidence"])
                categories.update(row["category"] for row in result.get("visual_observations", []))
                if result["visual_source_kind"] == "frame":
                    assert result["sampling"]["base_fps"] == 1
                    assert result["sampling"]["selected_frames"] == sum(row.source_kind == "frame" for row in materials)
            for report in reports.values():
                if args.verify:
                    assert_report_integrity(session, report.result)
                for key in ("main_directions", "topic_tendencies", "frequently_discussed_entities", "key_claims_with_evidence",
                            "creator_preferences_verified", "preferences_not_attributed_to_creator", "visual_observations"):
                    report_refs += sum(len(item["evidence"]) for item in report.result.get(key, []))
            runs = [run for run in session.scalars(select(AnalysisRun)) if run.id not in baseline_runs]
            assert all(run.provenance == "real_model" for run in runs), "Fixture data cannot count as live acceptance"
            providers = {run.metrics.get("provider") for run in runs if run.metrics.get("requests", 0)}
            assert providers <= {"chatgpt_codex"}, "This audit only covers the independently authorized Codex route"
            models = sorted({run.model_id for run in runs})
            reasoning = sorted({run.metrics["reasoning_effort"] for run in runs if run.metrics.get("reasoning_effort")})
            unknown = 0
            for run in runs:
                count = run.metrics.get("unreported_requests")
                if count is None:
                    count = 0 if run.metrics.get("usage_reported") else run.metrics.get("requests", 0)
                    if run.status == "failed" and run.error_code in {"timeout", "CodexError"} and run.metrics.get("usage_reported"):
                        count = 1  # Older process recorded only aggregate usage; this is a lower bound.
                unknown += count
            all_passed = all(item["passed"] for item in cases)
            result = {"test_type": "REAL_TEN_CREATOR_JOINT_ACCEPTANCE", "version": "0.1.10",
                "observed_at": datetime.now(timezone(timedelta(hours=8))).isoformat(),
                "status": "passed" if all_passed and args.verify else "in_progress",
                "integrity_revalidated": args.verify, "source_worker_not_tauri_ui": True,
                "human_semantic_acceptance": False, "unique_creators_encountered": len(authors),
                "profile_cases_passed": sum(item["passed"] and item["kind"] == "profile" for item in cases),
                "single_video_cases_passed": sum(item["passed"] and item["kind"] == "video" for item in cases),
                "current_policy_unique_works": len(selected), "analysis_bases": dict(bases),
                "actual_frame_materials": frame_count, "actual_image_materials": image_count,
                "asr_materials": asr_count, "per_video_evidence_references": refs,
                "creator_reports": len(reports), "report_evidence_references": report_refs,
                "visual_observation_categories": dict(categories), "largest_base_frame_gap_ms": max_gap,
                "new_analysis_runs": len(runs), "new_requests": sum(run.metrics.get("requests", 0) for run in runs),
                "reported_input_tokens": sum(run.metrics.get("prompt_tokens", 0) for run in runs),
                "reported_output_tokens": sum(run.metrics.get("completion_tokens", 0) for run in runs),
                "reported_cached_input_tokens": sum(run.metrics.get("cached_prompt_tokens", 0) for run in runs),
                "unreported_usage_requests_at_least": unknown, "usage_is_complete": not unknown and not any(run.status == "running" for run in runs),
                "api_key_used": False, "models": models, "reasoning_levels": reasoning,
                "run_statuses": dict(Counter(run.status for run in runs)), "cases": cases}
            if args.require_complete:
                assert all_passed and args.verify and len(authors) == 10 and len(reports) == 10, "Acceptance is incomplete"
            return result
    finally:
        engine.dispose()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("manifest", type=Path); parser.add_argument("--data-dir", type=Path, required=True)
    parser.add_argument("--baseline", type=Path, required=True); parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--verify", action="store_true"); parser.add_argument("--require-complete", action="store_true")
    args = parser.parse_args(); result = audit(args)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf8")
    print(json.dumps({key: value for key, value in result.items() if key != "cases"}))
