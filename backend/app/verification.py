"""Manual labels are a separate, append-only layer on one analysis version."""
import json
from typing import Annotated, Literal

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field
from collections import Counter
from sqlalchemy import select, tuple_

from .evidence import assert_analysis_integrity, segments_for_version
from .models import Verification, VideoAnalysis


class Label(BaseModel):
    model_config = ConfigDict(extra="forbid")
    target: str = Field(max_length=64)
    verdict: Literal["supported", "partial", "unsupported", "corrected", "unrated"]
    note: str = Field(default="", max_length=1200)
    segment_ids: list[Annotated[int, Field(strict=True, ge=0)]] = Field(default_factory=list, max_length=12)


def targets(result):
    items = {"summary": (result["summary"], result["summary_evidence"])}
    for key in ("visual_observations", "key_claims", "explicitly_stated_preferences",
                "discussed_entities", "cross_checks", "edit_suggestions", "mechanisms"):
        group = (result.get("propagation") or {}) if key == "mechanisms" else result
        for i, item in enumerate(group.get(key, [])):
            text = " · ".join(item[k] for k in ("moment", "explanation", "text", "issue", "action") if k in item)
            items[f"{key}-{i}"] = (text, item["evidence"])
    topics = {e["topic"]: e["evidence"] for e in result.get("topic_evidence", [])}
    for i, topic in enumerate(result.get("secondary_topics", [])):
        items[f"topic-{i}"] = (topic, topics.get(topic, []))
    return items


def quality(analyses, history):
    """Non-empty citations measure availability, not whether a claim is true."""
    latest = {(row.analysis_id, row.target): row.verdict for row in history}
    counts = Counter()
    for analysis in analyses:
        for target, (_, refs) in targets(analysis.result).items():
            counts["total"] += 1
            counts["cited"] += bool(refs)
            counts[latest.get((analysis.id, target), "unrated")] += 1
    n = counts["supported"] + counts["partial"] + counts["unsupported"]
    keys = ("total", "cited", "supported", "partial", "unsupported", "corrected", "unrated")
    return {**{key: counts[key] for key in keys}, "rated": n,
            "support_rate": round(counts["supported"] / n, 4) if n else None}


def measured_report(session, result):
    # Resolve exactly the versions in the immutable report, not today's latest analyses.
    versions = {tuple(item.split(":", 2)) for item in result.get("evidence_versions", [])}
    if not versions or any(len(key) != 3 for key in versions):
        return result
    keys = tuple_(VideoAnalysis.video_id, VideoAnalysis.analysis_version, VideoAnalysis.transcript_version)
    analyses = list(session.scalars(select(VideoAnalysis).where(keys.in_(versions))))
    if len(analyses) != len(versions):
        return result
    history = session.scalars(select(Verification).where(
        Verification.analysis_id.in_([a.id for a in analyses])).order_by(Verification.id))
    return {**result, "quality": quality(analyses, history)}


def register_verification(api, factory):
    route = "/videos/{video_id}/analyses/{version}/verification"

    def get_row(session, video_id, version):
        row = session.scalar(select(VideoAnalysis).filter_by(video_id=video_id, analysis_version=version))
        if not row:
            raise HTTPException(404, "分析版本不存在")
        return row

    def records(session, row):
        entries = session.scalars(select(Verification).filter_by(analysis_id=row.id).order_by(Verification.id))
        return [dict(id=x.id, target=x.target, verdict=x.verdict, note=x.note,
                     segment_ids=x.segment_ids, created_at=x.created_at.isoformat()) for x in entries]

    @api.get(route)
    def history(video_id: str, version: str):
        with factory() as session:
            return records(session, get_row(session, video_id, version))

    @api.post(route)
    def append_label(video_id: str, version: str, body: Label):
        with factory.begin() as session:
            row = get_row(session, video_id, version)
            if body.target not in targets(row.result):
                raise HTTPException(422, "该版本中不存在此观察")
            valid = {x.segment_id for x in segments_for_version(session, video_id, row.transcript_version)}
            if len(set(body.segment_ids)) != len(body.segment_ids) or set(body.segment_ids) - valid:
                raise HTTPException(422, "材料不属于当前版本或有重复")
            if body.verdict == "corrected" and not body.note.strip() and not body.segment_ids:
                raise HTTPException(422, "请填写修正内容或关联替代证据")
            session.add(Verification(analysis_id=row.id, **body.model_dump()))
            session.flush()
            return records(session, row)

    @api.get(route + "/export")
    def export(video_id: str, version: str):
        with factory() as session:
            row = get_row(session, video_id, version)
            try:
                assert_analysis_integrity(session, row)
            except ValueError as error:
                raise HTTPException(409, str(error)) from None
            history_rows = records(session, row)
            latest = {x["target"]: x for x in history_rows}
            observations = [{"target": key, "text": text, "evidence": refs, "latest": latest.get(key)}
                            for key, (text, refs) in targets(row.result).items()]
            data = dict(schema="verification-v1", video_id=video_id, analysis_version=version,
                        transcript_version=row.transcript_version, provenance=row.result.get("provenance"),
                        observations=observations, history=history_rows,
                        quality=quality([row], session.scalars(select(Verification).filter_by(
                            analysis_id=row.id).order_by(Verification.id))))
            return {"filename": f"verification-{video_id}-{version}.json",
                    "content": json.dumps(data, ensure_ascii=False, indent=2)}
