"""Persistence-backed evidence inspection and subtitle export."""

from pathlib import Path

from sqlalchemy import select
from sqlalchemy.orm import Session

from .subtitle_track import TIMED
from .models import TranscriptSegment, VisualMaterial, VideoAnalysis, VideoRecord


def segments_for_version(session: Session, video_id: str, transcript_version: str):
    spoken = list(session.scalars(select(TranscriptSegment).where(
        TranscriptSegment.video_id == video_id,
        TranscriptSegment.transcript_version == transcript_version,
    ).order_by(TranscriptSegment.segment_id)))
    if spoken:
        return spoken
    return list(session.scalars(select(VisualMaterial).where(VisualMaterial.video_id == video_id,
        VisualMaterial.transcript_version == transcript_version).order_by(VisualMaterial.segment_id)))


def milliseconds_to_srt(ms: int, vtt: bool = False) -> str:
    h, rem = divmod(ms, 3_600_000)
    m, rem = divmod(rem, 60_000)
    s, frac = divmod(rem, 1000)
    return f"{h:02}:{m:02}:{s:02}{'.' if vtt else ','}{frac:03}"


def subtitles_text(segments: list[TranscriptSegment], fmt: str) -> str:
    if fmt not in {"srt", "vtt"}:
        raise ValueError("fmt must be srt or vtt")
    if any(getattr(item, "source_kind", "asr") not in TIMED for item in segments):
        raise ValueError("画面和文案材料不是语音字幕，不能导出为 SRT/VTT")
    result = ["WEBVTT", ""] if fmt == "vtt" else []
    for i, item in enumerate(segments, 1):
        if fmt == "srt":
            result.append(str(i))
        result.append(f"{milliseconds_to_srt(item.start_ms, fmt == 'vtt')} --> {milliseconds_to_srt(item.end_ms, fmt == 'vtt')}")
        result.extend([item.text, ""])
    return "\n".join(result).rstrip() + "\n"


def verify_material(item):
    if isinstance(item, VisualMaterial) and item.asset_path:
        import hashlib
        path = Path(item.asset_path)
        if not path.is_file() or hashlib.sha256(path.read_bytes()).hexdigest() != item.asset_sha256:
            raise ValueError("原始图片或抽样画面不存在或校验不一致")


def assert_analysis_integrity(session: Session, analysis: VideoAnalysis) -> None:
    """Check persisted citations before export; storage also can be tampered."""
    indexed = {x.segment_id: x for x in segments_for_version(session, analysis.video_id, analysis.transcript_version)}
    result = analysis.result
    from .insights import GROUNDED_FIELDS, validate_checks
    all_refs = list(result.get("summary_evidence", []))
    for key in GROUNDED_FIELDS:
        for entry in result.get(key, []):
            if not entry.get("evidence"):
                raise ValueError("选题、对照或试改建议缺少证据")
            all_refs.extend(entry["evidence"])
    if "grounding-v1" in result.get("analysis_policy", ""):
        topics = [t["topic"] for t in result.get("topic_evidence", [])]
        if len(set(topics)) != len(topics) or set(topics) != set(result["secondary_topics"]):
            raise ValueError("逐题引用不完整")
    for key in ("key_claims", "explicitly_stated_preferences", "discussed_entities", "visual_observations"):
        for statement in result.get(key, []):
            all_refs.extend(statement.get("evidence", []))
    propagation = result.get("propagation")
    if propagation:
        for mechanism in propagation["mechanisms"]:
            if not mechanism.get("evidence"):
                raise ValueError("传播机制缺少原始证据")
            all_refs.extend(mechanism["evidence"])
    for item in indexed.values():
        verify_material(item)
    source_version = result.get("source_transcript_version")
    if result.get("has_effective_speech") and source_version:
        original = segments_for_version(session, analysis.video_id, source_version)
        copied = [item for item in indexed.values() if getattr(item, "source_kind", "asr") in TIMED]
        if sorted((item.start_ms, item.end_ms, item.text, item.source_kind) for item in original) != sorted(
                (item.start_ms, item.end_ms, item.text, item.source_kind) for item in copied):
            raise ValueError("联合材料中的语音与原始ASR版本不一致")
    for ref in all_refs:
        item = indexed.get(ref.get("segment_id"))
        if (item is None or ref.get("video_id") != analysis.video_id
                or ref.get("transcript_version") != analysis.transcript_version
                or ref.get("start_ms") != item.start_ms or ref.get("end_ms") != item.end_ms
                or ref.get("source_kind", "asr") != getattr(item, "source_kind", "asr")
                or ref.get("asset_id") != getattr(item, "asset_id", None)):
            raise ValueError("Persisted analysis has broken evidence references")
    validate_checks(result.get("cross_checks", []))


def assert_report_integrity(session: Session, result: dict) -> None:
    """Resolve every exported report anchor against immutable storage.

    Do not render a stale report as evidentiary when a transcript/version has
    been removed or a source URL was tampered with.
    """
    refs: list[dict] = []
    for name in ("main_directions", "topic_tendencies", "frequently_discussed_entities"):
        for item in result.get(name, []):
            refs.extend(item.get("evidence", []))
    for name in ("key_claims_with_evidence", "creator_preferences_verified",
                 "preferences_not_attributed_to_creator", "visual_observations"):
        for item in result.get(name, []):
            refs.extend(item.get("evidence", []))
    for rows in result.get("patterns", {}).values():
        for group in rows:
            refs.extend(group.get("evidence", []))
    for group in result.get("propagation_examples", []):
        for item in group["examples"]:
            if not item.get("evidence"):
                raise ValueError("传播例证缺少原始证据")
            refs.extend(item["evidence"])
    material_cache = {}
    verified_files = set()
    verified_analyses = set()
    for ref in refs:
        video_id = ref.get("video_id")
        transcript_version = ref.get("transcript_version")
        segment_id = ref.get("segment_id")
        if not isinstance(video_id, str) or not isinstance(transcript_version, str) or type(segment_id) is not int:
            raise ValueError("报告证据索引字段非法")
        video = session.get(VideoRecord, video_id)
        if video is None or video.source_url != ref.get("source_url") or video.platform_video_id != ref.get("platform_video_id"):
            raise ValueError("报告来源视频已不存在或来源信息发生变化")
        key = (video_id, transcript_version)
        if key not in material_cache:
            material_cache[key] = {item.segment_id: item for item in segments_for_version(session, *key)}
        part = material_cache[key].get(segment_id)
        if part is None or part.start_ms != ref.get("start_ms") or part.end_ms != ref.get("end_ms"):
            raise ValueError("报告引用的字幕版本或时间戳已失效")
        if ref.get("source_kind", "asr") != getattr(part, "source_kind", "asr") or ref.get("asset_id") != getattr(part, "asset_id", None):
            raise ValueError("报告证据的来源类型或图片索引已失效")
        if getattr(part, "asset_id", None) not in verified_files:
            verify_material(part)
            if getattr(part, "asset_id", None):
                verified_files.add(part.asset_id)
        analysis_version = ref.get("analysis_version")
        if analysis_version and (video_id, analysis_version, transcript_version) not in verified_analyses:
            analysis = session.scalar(select(VideoAnalysis).where(VideoAnalysis.video_id == video_id,
                VideoAnalysis.analysis_version == analysis_version))
            if analysis is None or analysis.transcript_version != transcript_version:
                raise ValueError("报告证据对应的分析版本已失效或材料版本不一致")
            if analysis.result.get("has_effective_speech"):
                assert_analysis_integrity(session, analysis)
            verified_analyses.add((video_id, analysis_version, transcript_version))
