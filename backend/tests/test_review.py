"""A versioned review must use stored materials; all provider responses here are fixtures."""
import copy
import json
import time

import pytest

from app import chatgpt_plan
from app.insights import EvidenceIntegrityError, OpenAICompatibleInsightGenerator, anchor_insight
from app.models import TaskRecord, TaskVideoRecord, TranscriptSegment, VideoAnalysis, VideoRecord


def draft():
    return {
        "summary": "测试材料：先问，再演示。", "summary_segment_ids": [7],
        "primary_domain": "教程", "secondary_topics": [], "content_format": "演示",
        "key_claims": [], "explicitly_stated_preferences": [],
        "propagation": {
            "thesis": "用问题设置观看理由。", "reuse": "在演示开始前提出问题。",
            "tradeoff": "问题与演示脱节时容易掉点。", "unassessed": ["retention", "payoff", "interaction"],
            "mechanisms": [{"stage": "hook", "moment": "开头说先猜结果。",
                "audience_response": "观众可能想对照自己的答案。",
                "explanation": "预测建立了等待演示的理由。", "verification": "对比首3秒留存。",
                "segment_ids": [7]}],
        },
    }


def test_provider_requires_review_and_disallows_fabricated_or_duplicate_citations():
    g = OpenAICompatibleInsightGenerator("https://example.invalid/v1", "fixture", "fixture")
    g.require_propagation = True
    good = draft()
    assert g.validate_response(json.dumps(good), {7})["propagation"]
    for ids in ([8], [7, 7], ["7"], [True]):
        bad = copy.deepcopy(good)
        bad["propagation"]["mechanisms"][0]["segment_ids"] = ids
        with pytest.raises(ValueError):
            g.validate_response(json.dumps(bad), {7})
    good.pop("propagation")
    with pytest.raises(EvidenceIntegrityError, match="缺少传播机制"):
        g.validate_response(json.dumps(good), {7})


def test_review_endpoint_reuses_exact_materials_and_preserves_versions(client, auth, monkeypatch):
    factory = client.app.state.session_factory
    calls = []

    class Generator:
        supports_visual = False
        require_propagation = True
        model = "fixture-model"
        cache_identity = "fixture-identity"
        last_run = {"requests": 1}

        async def generate(self, rows):
            calls.append([(row.segment_id, row.text) for row in rows])
            return draft()

    monkeypatch.setattr(chatgpt_plan, "make_review_generator", lambda *args: Generator())
    with factory.begin() as session:
        video = VideoRecord(platform="douyin", platform_video_id="88888888888", author_platform_id="fixture",
            title="合成作品", source_url="https://www.douyin.com/video/88888888888")
        session.add(video)
        session.flush()
        video_id = video.id
        row = TranscriptSegment(video_id=video_id, transcript_version="saved", segment_id=7,
            start_ms=100, end_ms=900, text="先猜结果。", model_version="fixture")
        session.add(row)
        prior = draft()
        prior.pop("propagation")
        result = anchor_insight(prior, video_id, "saved", [row]).model_dump(mode="json")
        session.add(VideoAnalysis(video_id=video_id, transcript_version="saved",
            analysis_version="old", model_id="fixture-model", result=result))
        profile = TaskRecord(platform="douyin", source_kind="profile", platform_id="fixture",
            source_url="https://www.douyin.com/user/fixture", input_text="fixture", max_videos=10, status="completed")
        session.add(profile)
        session.flush()
        profile_id = profile.id
        session.add(TaskVideoRecord(task_id=profile_id, video_id=video_id, status="completed"))

    lookup = {"input_text": "测试 https://www.douyin.com/video/88888888888?share=1"}
    assert client.post("/api/saved-source", json=lookup).status_code == 401
    match = client.post("/api/saved-source", headers=auth, json=lookup).json()
    assert match["video_id"] == video_id and match["version"] == "old"
    assert client.post("/api/saved-source", headers=auth, json={
        "input_text": "https://weixin.qq.com/sph/88888888888"}).json() is None
    assert len(client.get("/api/tasks", headers=auth).json()) == 1
    base = f"/api/videos/{video_id}/analyses/"
    assert client.post(base+"old/review").status_code == 401
    assert client.post(base+"bad/review", headers=auth).status_code == 404
    for _ in range(2):
        task = client.post(base+"old/review", headers=auth).json()
        for _ in range(100):
            task = client.get("/api/tasks/"+task["id"], headers=auth).json()
            if task["status"] not in {"queued", "running"}:
                break
            time.sleep(.02)
        assert task["status"] == "completed"
    assert calls == [[(7, "先猜结果。")]]
    formats = client.get(f"/api/videos/{video_id}", headers=auth).json()["analyses"]
    assert len(formats) == 2 and all(a["transcript_version"] == "saved" for a in formats)
    assert not client.get(base+"old", headers=auth).json()["propagation"]
    outputs = [item for item in client.get("/api/tasks", headers=auth).json() if item["source_kind"]=="review"]
    assert len(outputs)==2 and {item["result_version"] for item in outputs} == {formats[0]["analysis_version"]}
    assert task["result_version"] == formats[0]["analysis_version"]
    assert task["stop_reason"] == "cached_review"
    new = base + formats[0]["analysis_version"]
    result = client.get(new, headers=auth).json()
    assert result["propagation"]["assessment_basis"] == "content_hypothesis"
    assert result["propagation"]["mechanisms"][0]["evidence"][0]["start_ms"] == 100
    assert "如何验证" in client.get(new+"/export/md", headers=auth).json()["content"]
    built = client.post(f"/api/tasks/{profile_id}/reports/build", headers=auth).json()
    report_id = built["id"]
    report = client.get(f"/api/reports/{report_id}", headers=auth).json()
    assert report["propagation_coverage"] == 1
    assert report["propagation_examples"][0]["examples"][0]["evidence"][0]["analysis_version"] == formats[0]["analysis_version"]
    with factory.begin() as session:
        row = session.query(VideoAnalysis).filter_by(analysis_version=formats[0]["analysis_version"]).one()
        bad = copy.deepcopy(row.result)
        bad["propagation"]["mechanisms"][0]["evidence"][0]["segment_id"] = 99
        row.result = bad
    assert client.get(new+"/export/md", headers=auth).status_code == 409
