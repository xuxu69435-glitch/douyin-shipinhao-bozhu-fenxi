"""Versioned single-work report export with validated local evidence."""
import json

from .evidence import assert_analysis_integrity, segments_for_version
from .models import VideoRecord
from .insights import MECHANISM_LABELS


def export_single_video(session, analysis, fmt):
    assert_analysis_integrity(session, analysis)
    video = session.get(VideoRecord, analysis.video_id)
    materials = segments_for_version(session, video.id, analysis.transcript_version)
    result = {"scope": "single_video", "video_id": video.id, "title": video.title,
        "platform": video.platform, "source_url": video.source_url,
        "platform_video_id": video.platform_video_id, "author_platform_id": video.author_platform_id or None,
        "source_metadata": video.source_metadata or {}, "media_sha256": video.media_sha256,
        "analysis_version": analysis.analysis_version, "transcript_version": analysis.transcript_version,
        "model_id": analysis.model_id, "created_at": analysis.created_at.isoformat(),
        "analysis": analysis.result,
        "materials": [{"segment_id": m.segment_id, "start_ms": m.start_ms, "end_ms": m.end_ms,
                       "source_kind": getattr(m, "source_kind", "asr"), "text": m.text,
                       "asset_sha256": getattr(m, "asset_sha256", None)} for m in materials]}
    if fmt == "json":
        content = json.dumps(result, ensure_ascii=False, indent=2)
    else:
        insight = analysis.result
        lines = [f"# {video.title or '单视频内容报告'}", "", f"来源：{video.source_url}",
            f"作者昵称：{result['source_metadata'].get('author_name', '未提供')}",
            "范围：仅本条作品；不代表对作者全部内容的判断。",
            f"模型：{analysis.model_id}", f"分析版本：{analysis.analysis_version}",
            f"材料版本：{analysis.transcript_version}", f"媒体 SHA256：{video.media_sha256}", ""]
        if result["source_metadata"].get("identifier_kind") == "preview_export":
            lines += ["标识说明：本作品通过微信预览材料取得；原生作品ID、作者ID未提供，内部来源标识不作为原生ID。", ""]
        by_id = {m.segment_id: m for m in materials}

        def evidence(refs):
            for ref in refs:
                m = by_id[ref["segment_id"]]
                span = ("无时间戳" if m.start_ms is None else f"{m.start_ms / 1000:.3f}秒" if m.end_ms is None
                        else f"{m.start_ms / 1000:.3f}–{m.end_ms / 1000:.3f}秒")
                lines.append(f"- 证据 #{m.segment_id}（{getattr(m, 'source_kind', 'asr')}，{span}）：{m.text}")

        review = insight.get("propagation")
        if review:
            lines += ["## 传播复盘", "", review["thesis"], "",
                "基于原片的传播假设；未使用播放、留存或互动数据核实。", ""]
            for stage, label in MECHANISM_LABELS.items():
                lines += [f"### {label}", ""]
                if stage in review["unassessed"]:
                    lines += ["现有材料不足以判断。", ""]
                for item in review["mechanisms"]:
                    if item["stage"] == stage:
                        lines += [item["moment"], "", f"机制：{item['explanation']}",
                            f"可能的观众反应：{item['audience_response']}", f"如何验证：{item['verification']}"]
                        evidence(item["evidence"])
                        lines.append("")
            lines += [f"可借鉴的做法：{review['reuse']}", "", f"适用边界：{review['tradeoff']}", ""]
        lines += ["## 内容摘要", "", insight["summary"], "",
            f"领域：{insight['primary_domain']}；主题：{'、'.join(insight['secondary_topics'])}；形式：{insight['content_format']}", ""]
        evidence(insight.get("summary_evidence", []))
        dims = {"subtitle": "字幕对照", "speech_visual": "口播与画面", "caption_content": "文案与内容",
                "tone": "措辞与表情", "opening_ending": "首尾呼应"}
        verdicts = {"aligned": "对应", "contrast": "有差异", "uncertain": "待核验"}
        for key, heading in (("topic_evidence", "选题证据"), ("cross_checks", "内容对照"), ("edit_suggestions", "试改建议")):
            if not insight.get(key):
                continue
            lines += ["", "## " + heading, ""]
            for entry in insight[key]:
                if key == "topic_evidence":
                    lines.append(entry["topic"])
                elif key == "cross_checks":
                    lines.append(f"{dims[entry['dimension']]} · {verdicts[entry['verdict']]}　{entry['text']}")
                else:
                    lines += [entry["issue"], "试改　" + entry["action"], "验证　" + entry["verification"]]
                evidence(entry["evidence"])
                lines.append("")
        for key, label in [("key_claims", "重要观点"), ("explicitly_stated_preferences", "明确表达的偏好"),
                           ("discussed_entities", "讨论对象"), ("visual_observations", "画面、剪辑与运镜")]:
            lines += ["", f"## {label}", ""]
            if not insight.get(key):
                lines.append("没有足够证据。")
            for item in insight.get(key, []):
                lines += [item["text"]]
                if "speaker_role" in item:
                    lines.append(f"归属：{item['speaker_role']}；依据：{item['attribution_basis']}")
                evidence(item.get("evidence", []))
                lines.append("")
        content = "\n".join(lines) + "\n"
    return {"filename": f"video-{video.id}-{analysis.analysis_version}.{fmt}", "format": fmt, "content": content}
