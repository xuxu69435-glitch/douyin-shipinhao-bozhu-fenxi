"""M2 deterministic creator-level statistics with provenance checked against DB.

The language model supplies only per-video labels and cited statements. The
program is responsible for ratios and never promotes a narrator to creator.
"""

import json
import re
import unicodedata
from collections import Counter, defaultdict
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from .creator_patterns import DOMAINS, TOPICS, group_labels, profile_summary
from .evidence import assert_analysis_integrity
from .insights import MECHANISM_LABELS
from .models import CreatorReport, TaskRecord, TaskVideoRecord, VideoAnalysis, VideoRecord
from .pipeline import version_key


class ReportNotReady(RuntimeError):
    pass


DOMAIN_ALIASES = {
    "ai": "人工智能", "a.i.": "人工智能", "人工智能技术": "人工智能", "人工智能": "人工智能",
    "科技数码": "科技", "科学技术": "科技", "科技": "科技",
    "生活日常": "生活", "日常生活": "生活", "生活": "生活",
}
THEME_ALIASES = {
    "ai工具": "AI工具", "人工智能工具": "AI工具", "ai tools": "AI工具", "ai tool": "AI工具",
    "大模型": "大语言模型", "llm": "大语言模型", "大语言模型": "大语言模型",
    "旅游": "旅行", "旅行": "旅行", "出游": "旅行",
}


def canonical_label(label: str, aliases: dict[str, str]) -> str:
    normalized = unicodedata.normalize("NFKC", label).strip()
    normalized = re.sub(r"\s+", " ", normalized)
    return aliases.get(normalized.casefold(), normalized)


def evidence_with_video(ref: dict[str, Any], video: VideoRecord,
                        analysis_version: str) -> dict[str, Any]:
    """All refs are pre-validated against persisted segments."""
    return {**ref, "platform_video_id": video.platform_video_id,
            "source_url": video.source_url, "analysis_version": analysis_version}


def build_creator_report(session: Session, task_id: str) -> CreatorReport:
    task = session.get(TaskRecord, task_id)
    if not task:
        raise ReportNotReady("任务不存在")
    if task.source_kind == "review":
        raise ReportNotReady("传播复盘只覆盖单条作品")
    linked = list(session.execute(select(VideoRecord, TaskVideoRecord).join(
        TaskVideoRecord, TaskVideoRecord.video_id == VideoRecord.id,
    ).where(TaskVideoRecord.task_id == task_id)).all())
    if not linked:
        raise ReportNotReady("尚未采集或关联任何作品，不能生成博主报告")

    creator_ids = {video.author_platform_id for video, _ in linked}
    if len(creator_ids) != 1:
        raise ReportNotReady("同一任务内出现不同作者ID，停止归纳")
    if len({video.platform for video, _ in linked}) != 1 or any(
            video.platform != task.platform for video, _ in linked):
        raise ReportNotReady("同一任务内作品平台不一致，停止归纳")
    creator_id = next(iter(creator_ids))
    if task.source_kind == "profile" and task.platform_id and task.platform_id != creator_id:
        raise ReportNotReady("任务主页作者ID与作品实际作者不一致")

    latest: list[tuple[VideoRecord, VideoAnalysis]] = []
    for video, assoc in linked:
        if assoc.status in {"failed", "no_speech", "cancelled"}:
            continue
        query = select(VideoAnalysis).where(VideoAnalysis.video_id == video.id)
        if assoc.result_version:
            query = query.where(VideoAnalysis.analysis_version == assoc.result_version)
        row = session.scalar(query.order_by(VideoAnalysis.created_at.desc(), VideoAnalysis.analysis_version.desc()))
        if row is None:
            continue
        assert_analysis_integrity(session, row)
        latest.append((video, row))
    if not latest:
        raise ReportNotReady("没有可用且通过证据校验的单视频分析结果")

    provenance_set = {analysis.result.get("provenance") for _, analysis in latest}
    if len(provenance_set) != 1 or provenance_set - {"real_model", "test_fixture"}:
        raise ReportNotReady("不同或未知来源的分析结果不能混合到同一报告")
    provenance = next(iter(provenance_set))
    evidence_versions = [f"{v.id}:{a.analysis_version}:{a.transcript_version}" for v, a in latest]
    evidence_version = version_key("evidence", *sorted(evidence_versions))
    task_stage_signature = json.dumps([(v.platform_video_id, assoc.status, assoc.error_code) for v, assoc in linked], ensure_ascii=False)
    report_version = version_key("report", task_id, evidence_version, "report-m2-v6-patterns", str(task.max_videos), task.stop_reason or "", task_stage_signature)
    cached = session.scalar(select(CreatorReport).where(
        CreatorReport.task_id == task_id, CreatorReport.report_version == report_version,
    ))
    if cached:
        return cached

    counts: dict[str, Counter[str]] = {"domain": Counter(), "theme": Counter(), "entity": Counter()}
    supports: dict[str, dict[str, list[dict[str, Any]]]] = {
        "domain": defaultdict(list), "theme": defaultdict(list), "entity": defaultdict(list),
    }
    statements = []
    verified_creator_preferences = []
    uncertain_preferences = []
    visual_observations = []
    mechanism_counts = Counter()
    mechanism_examples = defaultdict(list)
    reviewed_count = 0
    supported_topics = Counter()
    areas, subjects, formats = (defaultdict(dict) for _ in range(3))
    dates = sorted(v.published_at.date().isoformat() for v, _ in latest if v.published_at)

    for video, analysis in latest:
        result = analysis.result
        if review := result.get("propagation"):
            reviewed_count += 1
            seen_stages = set()
            for item in review["mechanisms"]:
                stage = item["stage"]
                if stage in seen_stages:
                    continue
                seen_stages.add(stage)
                mechanism_counts[stage] += 1
                if len(mechanism_examples[stage]) < 3:
                    mechanism_examples[stage].append({**item, "title": video.title,
                        "evidence": [evidence_with_video(ref, video, analysis.analysis_version) for ref in item["evidence"]]})
        for observation in result.get("visual_observations", []):
            visual_observations.append({"category": observation["category"], "text": observation["text"],
                "evidence": [evidence_with_video(ref, video, analysis.analysis_version) for ref in observation["evidence"]]})
        refs = [evidence_with_video(ref, video, analysis.analysis_version)
                for ref in result["summary_evidence"]]
        domain = canonical_label(result["primary_domain"], DOMAIN_ALIASES)
        if fmt := canonical_label(result.get("content_format", ""), {}):
            formats[fmt][video.id] = refs
        if domain:
            areas[domain][video.id] = refs
            counts["domain"][domain] += 1
            supports["domain"][domain].extend(refs[:3])
        topic_refs = defaultdict(dict)
        for entry in result.get("topic_evidence", []):
            label = canonical_label(entry["topic"], THEME_ALIASES)
            for ref in entry["evidence"]:
                topic_refs[label][ref["segment_id"]] = evidence_with_video(ref, video, analysis.analysis_version)
        for name in sorted({canonical_label(x, THEME_ALIASES) for x in result.get("secondary_topics", [])}):
            if name:
                subjects[name][video.id] = list(topic_refs[name].values())
                counts["theme"][name] += 1
                if topic_refs[name]:
                    supports["theme"][name].extend(topic_refs[name].values())
                    supported_topics[name] += 1
        per_video_entities = set()
        for entity in result.get("discussed_entities", []):
            name = canonical_label(entity["text"], {})
            if not name or name in per_video_entities:
                continue
            per_video_entities.add(name)
            counts["entity"][name] += 1
            supports["entity"][name].extend([
                evidence_with_video(ref, video, analysis.analysis_version)
                for ref in entity["evidence"]
            ])
        for kind in ("key_claims", "explicitly_stated_preferences"):
            for value in result.get(kind, []):
                obj = {
                    "text": value["text"], "speaker_role": value["speaker_role"],
                    "attribution_basis": value["attribution_basis"],
                    "creator_identity_verified": bool(value.get("creator_identity_verified", False)),
                    "source_video_id": video.id,
                    "evidence": [evidence_with_video(ref, video, analysis.analysis_version)
                                 for ref in value["evidence"]],
                }
                if kind == "key_claims":
                    statements.append(obj)
                elif obj["speaker_role"] == "creator" and obj["creator_identity_verified"]:
                    verified_creator_preferences.append(obj)
                else:
                    uncertain_preferences.append(obj)

    total = len(latest)

    def percentage_rows(key: str):
        return [{"name": name, "count": count, "percentage": round(100 * count / total, 2),
                 "evidence": supports[key][name][:12]}
                for name, count in sorted(counts[key].items(), key=lambda x: (-x[1], x[0]))]

    failed = [{"platform_video_id": video.platform_video_id,
               "code": assoc.error_code or assoc.status,
               "message": assoc.error_message or ""}
              for video, assoc in linked if assoc.status in {"failed", "cancelled"}]
    no_speech = [video.platform_video_id for video, assoc in linked if assoc.status == "no_speech"]
    patterns = dict(domains=group_labels(areas, DOMAINS, total),
                    topics=group_labels(subjects, TOPICS, total),
                    formats=group_labels(formats, {}, total))
    domains = percentage_rows("domain")
    themes = percentage_rows("theme")
    for row in themes:
        row["supported_works"] = supported_topics[row["name"]]
    result = {
        "schema_version": "report-m2-v1", "topic_policy": "per-topic-v1", "provenance": provenance,
        "task_id": task_id, "creator_platform_id": creator_id,
        "sample": {
            "requested_limit": task.max_videos,
            "collected_count": len(linked), "analyzed_count": total,
            "multimodal_analyzed_count": sum(a.result.get("analysis_basis") == "multimodal" for _, a in latest),
            "visual_analyzed_count": sum(a.result.get("analysis_basis") in {"visual_and_caption", "multimodal"} for _, a in latest),
            "no_speech_visual_count": sum(a.result.get("visual_source_kind") == "frame" and not a.result.get("has_effective_speech", False) for _, a in latest),
            "no_speech_total_count": len(no_speech) + sum(a.result.get("visual_source_kind") == "frame" and not a.result.get("has_effective_speech", False) for _, a in latest),
            "failed_count": len(failed), "no_speech_count": len(no_speech),
            "unanalysed_count": len(linked) - total - len(failed) - len(no_speech),
            "stop_reason": task.stop_reason, "failed_videos": failed,
            "no_speech_platform_ids": no_speech,
        },
        "patterns": patterns,
        "published_range": {"first": dates[0], "last": dates[-1], "dated": len(dates)} if dates else None,
        "main_directions": domains,
        "topic_tendencies": themes,
        "frequently_discussed_entities": percentage_rows("entity"),
        "key_claims_with_evidence": statements,
        "creator_preferences_verified": verified_creator_preferences,
        "preferences_not_attributed_to_creator": uncertain_preferences,
        "visual_observations": visual_observations,
        "propagation_coverage": reviewed_count,
        "propagation_examples": [
            {"stage": stage, "work_count": mechanism_counts[stage], "examples": mechanism_examples[stage]}
            for stage in MECHANISM_LABELS
        ] if reviewed_count else [],
        "business_claim": None,  # M2 cannot infer someone's business from general topic labels.
        "summary": profile_summary(**patterns, total=total),
        "evidence_versions": sorted(evidence_versions),
    }
    report = CreatorReport(task_id=task_id, report_version=report_version,
                           evidence_version=evidence_version, result=result)
    session.add(report)
    session.flush()
    return report


def export_report_markdown(result: dict[str, Any]) -> str:
    sample = result["sample"]
    out = [
        "# 博主公开内容分析报告", "",
        f"来源性质：{result['provenance']}（test_fixture仅用于测试，不代表真实模型结果）", "",
        f"作者平台ID：`{result['creator_platform_id']}`", "",
        f"分析范围：要求最多{sample['requested_limit']}条；实际关联{sample['collected_count']}条；有效{sample['analyzed_count']}条；失败{sample['failed_count']}条；无有效语音{sample.get('no_speech_total_count', sample['no_speech_count'])}条，其中{sample.get('no_speech_visual_count', 0)}条已用画面及文案分析。", "",
        f"停止原因：{sample['stop_reason'] or '未记录'}", "",
        "## 概览", "", result["summary"], "",
    ]
    if q := result.get("quality"):
        rate = f"{q['support_rate']:.1%}" if q["rated"] else "待核验"
        out += [f"引用覆盖 {q['cited']}/{q['total']} · 人工充分支持率 {rate}（有效判断 {q['rated']} 条）",
                f"充分 {q['supported']} · 部分 {q['partial']} · 不符 {q['unsupported']} · 人工修正 {q['corrected']} · 待核验 {q['unrated']}", ""]
    if patterns := result.get("patterns"):
        out += ["## 跨作品归纳", "", "每组按作品去重，选题可交叉。仅代表本批样本。", ""]
        for key, title in (("domains","内容方向"), ("formats","形式"), ("topics","选题")):
            for item in patterns[key]:
                if item["count"] >= 2:
                    out.append(f"- {title} · {item['name']} · {item['count']} 条（{'、'.join(item['labels'])}）")
        out.append("")
    if result.get("propagation_coverage"):
        out += ["## 传播复盘", "",
            f"{result['propagation_coverage']} / {sample['analyzed_count']} 条有效作品有传播复盘。以下是基于内容的假设与例证，未核实实际传播效果。", ""]
        for group in result["propagation_examples"]:
            out += [f"### {MECHANISM_LABELS[group['stage']]} · {group['work_count']} 条有线索", ""]
            for item in group["examples"]:
                out += [f"- **{item['title']}**：{item['moment']}", f"  - {item['explanation']}",
                        f"  - 可能的观众反应：{item['audience_response']}", f"  - 如何验证：{item['verification']}"]
                for ref in item["evidence"]:
                    out.append(f"  - [原作品]({ref['source_url']}) · 材料{ref['segment_id']} · 版本`{ref['transcript_version']}`")
            out.append("")
    for title, key in (("主要领域", "main_directions"), ("选题倾向", "topic_tendencies"),
                       ("高频讨论对象", "frequently_discussed_entities")):
        out += [f"## {title}", ""]
        if not result[key]:
            out += ["暂无可证实的统计结果。", ""]
        for item in result[key]:
            out += [f"- {item['name']}：{item['count']}条（{item['percentage']}%）"]
            if key == "topic_tendencies":
                if "supported_works" not in item:
                    out.append("  - 旧版摘要引用，未按选题核验。可重新生成报告。")
                    continue
                out.append(f"  - 有逐题引用的作品 {item['supported_works']}/{item['count']}，其余待核验。")
            for ref in item["evidence"]:
                out += [f"  - 证据：[原作品]({ref['source_url']}) · {ref.get('source_kind', 'asr')} · {str(ref['start_ms']) + '毫秒' if ref['start_ms'] is not None else '无时间戳'} · 材料{ref['segment_id']} · 证据版本`{ref['transcript_version']}`"]
        out.append("")
    visual_labels = {"camera_movement":"运镜", "editing":"剪辑", "composition":"构图", "on_screen_text":"画面文字", "visual_content":"画面内容"}
    observations = result.get("visual_observations", [])
    if observations:
        out += ["## 画面与制作观察", "", "按实际作品列出；镜头运动不等于人物运动，未作上传者身份认证。", ""]
        for item in observations:
            out.append(f"- {visual_labels.get(item['category'], item['category'])}：{item['text']}")
            for ref in item["evidence"]:
                out.append(f"  - [原作品]({ref['source_url']}) · {str(ref['start_ms']) + '毫秒' if ref['start_ms'] is not None else '无时间戳'} · 材料{ref['segment_id']} · 版本`{ref['transcript_version']}`")
        out.append("")
    out += ["## 主体归属与偏好", ""]
    if result["creator_preferences_verified"]:
        for item in result["creator_preferences_verified"]:
            out.append(f"- {item['text']}（已核实归属；证据段：{item['evidence'][0]['segment_id']}）")
    else:
        out.append("无经过独立身份核实的博主本人偏好；视频叙述者和引用对象的表达不归因于博主。")
    if result["preferences_not_attributed_to_creator"]:
        out += ["", "### 视频中出现但未归属于博主的偏好表达", ""]
        for item in result["preferences_not_attributed_to_creator"]:
            ref = item["evidence"][0]
            out.append(f"- [{item['speaker_role']}] {item['text']} · [来源]({ref['source_url']}) · 字幕段{ref['segment_id']}")
    out += ["", "## 主要业务归纳", "", "公开证据不足，暂不推断主营业务。", ""]
    if sample["failed_videos"]:
        out += ["## 失败作品", ""]
        for item in sample["failed_videos"]:
            out += [f"- `{item['platform_video_id']}`：{item['code']} — {item['message']}"]
        out.append("")
    return "\n".join(out)
