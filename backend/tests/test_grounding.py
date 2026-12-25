"""Test fixtures only. No live requests or personal data."""
import copy
import json
from types import SimpleNamespace

import pytest

from app.insights import OpenAICompatibleInsightGenerator, anchor_insight, insight_policy
from app.models import VideoRecord, VisualMaterial, VideoAnalysis, TaskRecord, TaskVideoRecord
from app.reporting import build_creator_report


def data():
    return dict(summary="先展示松鼠，再展示合影", summary_segment_ids=[0, 1, 2],
        primary_domain="生活", secondary_topics=["松鼠", "人物留影"], content_format="合成",
        key_claims=[], explicitly_stated_preferences=[],
        topic_evidence=[dict(topic="松鼠", segment_ids=[2]), dict(topic="人物留影", segment_ids=[3])],
        visual_observations=[dict(text="花坛前合影", category="composition", segment_ids=[3])],
        cross_checks=[dict(dimension="speech_visual", verdict="aligned", text="同为松鼠", segment_ids=[1, 2])],
        edit_suggestions=[dict(issue="人物出现较晚", action="把合影提前", verification="比较开头留存", segment_ids=[3])])


def materials():
    return [SimpleNamespace(segment_id=i, source_kind=k, start_ms=t, end_ms=e, text=s,
                            video_id="test", transcript_version="v") for i,(k,t,e,s) in enumerate([
        ("caption", None, None, "花展"), ("asr", 0, 1000, "松鼠"), ("frame", 0, None, "首帧"),
        ("frame", 4022, None, "合影")])]


def test_contract_checks_topic_identity_modality_window_and_policy():
    gen = OpenAICompatibleInsightGenerator("https://example.invalid", "fixture", "fixture")
    gen._visual_materials = materials()
    policy = insight_policy(gen, True)
    gen.require_grounding = True
    assert insight_policy(gen, True) != policy
    def parse(d):
        return gen.validate_response(json.dumps(d), {0, 1, 2, 3})
    assert parse(data())["topic_evidence"][1]["segment_ids"] == [3]
    for bad_ids in ([1, 3], [0, 2], [1], [1, 1], [2], [99], [True, 2]):
        bad = data()
        bad["cross_checks"][0]["segment_ids"] = bad_ids
        with pytest.raises(ValueError):
            parse(bad)
    for field in ("topic_evidence", "cross_checks", "edit_suggestions"):
        bad = data()
        bad.pop(field)
        with pytest.raises(ValueError):
            parse(bad)
    bad = data()
    bad["topic_evidence"][1]["topic"] = "松鼠"
    with pytest.raises(ValueError):
        parse(bad)
    good = data()
    good["cross_checks"][0].update(dimension="caption_content",segment_ids=[0,3])
    assert parse(good)


def seed(client, legacy=False):
    with client.app.state.session_factory.begin() as db:
        db.add(VideoRecord(id="test", platform="douyin", platform_video_id="one", author_platform_id="a",
                           source_url="fixture://one", title="合成场景"))
        db.add(TaskRecord(id="t", source_kind="profile", platform="douyin", platform_id="a",
                          input_text="fixture", source_url="fixture://a", max_videos=10, status="completed"))
        db.flush()
        db.add(TaskVideoRecord(task_id="t",video_id="test", status="completed"))
        parts = [VisualMaterial(**vars(m)) for m in materials()]
        db.add_all(parts)
        db.flush()
        result = anchor_insight(data(), "test", "v", parts, "test_fixture").model_dump(mode="json")
        if legacy:
            result.pop("topic_evidence")
        for ver in ("a", "b"):
            db.add(VideoAnalysis(analysis_version=ver, video_id="test", transcript_version="v",
                                 result=result, model_id="fixture"))


@pytest.mark.parametrize("legacy", [False, True])
def test_portrait_uses_4022_not_squirrel_and_legacy_abstains(client, auth, legacy):
    seed(client,legacy)
    with client.app.state.session_factory.begin() as db:
        report = build_creator_report(db, "t")
        by_name = {item["name"]:item for item in report.result["topic_tendencies"]}
        person = by_name["人物留影"]
        assert person["supported_works"] == int(not legacy)
        assert [x["start_ms"] for x in person["evidence"]] == ([] if legacy else [4022])
        assert [x["start_ms"] for x in by_name["松鼠"]["evidence"]] == ([] if legacy else [0])
    assert client.get("/api/reports/"+report.id,headers=auth).status_code == 200


def test_quality_tracks_latest_ratings_only_for_pinned_analyses(client,auth):
    seed(client)
    with client.app.state.session_factory.begin() as db:
        row = build_creator_report(db, "t")
        pinned = row.result["evidence_versions"][0].split(":")[1]
    def check():
        return client.get("/api/reports/"+row.id, headers=auth).json()["quality"]
    def label(version,target,verdict):
        r = client.post(f"/api/videos/test/analyses/{version}/verification", headers=auth,
                        json=dict(target=target,verdict=verdict,note="fixture"))
        assert r.status_code == 200
    label("a" if pinned=="b" else "b", "summary", "supported")
    assert check()["support_rate"] is None
    label(pinned,"topic-1","unsupported")
    label(pinned,"topic-1","partial")
    label(pinned,"summary","supported")
    assert check()["rated"] == 2 and check()["support_rate"] == .5
    label(pinned,"topic-1","corrected")
    assert check()["corrected"] == 1 and check()["support_rate"] == 1
    label(pinned,"summary","unrated")
    assert check()["rated"] == 0 and check()["support_rate"] is None


def test_annotations_are_version_scoped_and_exportable(client,auth):
    seed(client)
    base = "/api/videos/test/analyses/a"
    route = base+"/verification"
    assert client.get(route).status_code == 401
    original = client.get(base,headers=auth).json()
    body = dict(target="topic-1", verdict="corrected", note="", segment_ids=[3])
    for change in (dict(target="topic-12"),dict(segment_ids=[4]),dict(segment_ids=[]),dict(segment_ids=[1,1])):
        assert client.post(route,headers=auth,json={**body,**change}).status_code == 422
    for mark in ("corrected","partial"):
        result = client.post(route,headers=auth,json={**body,"verdict":mark})
        assert result.status_code == 200
    assert len(result.json())==2
    assert client.get(route.replace("/a/","/b/"),headers=auth).json()==[]
    assert client.get(base,headers=auth).json()==original
    exported = json.loads(client.get(route+"/export",headers=auth).json()["content"])
    assert exported["history"][0]["verdict"]=="corrected"
    assert [r["latest"]["verdict"] for r in exported["observations"] if r["latest"]]==["partial"]
    md=client.get(base+"/export/md",headers=auth).json()["content"]
    assert "4.022秒" in md and "试改建议" in md and "口播与画面" in md
    with client.app.state.session_factory.begin() as db:
        row=db.query(VideoAnalysis).filter_by(analysis_version="a").one()
        broken=copy.deepcopy(row.result)
        broken["edit_suggestions"][0]["evidence"][0]["start_ms"]=0
        row.result=broken
    assert client.get(base+"/export/md",headers=auth).status_code==409


def test_library_scoped_and_paged(client,auth):
    with client.app.state.session_factory.begin() as db:
        for i in range(203):
            db.add(VideoRecord(platform="local" if i==0 else "douyin",platform_video_id=str(i),
                   author_platform_id="a",title="fixture",source_url="fixture://a"))
    batches=[client.get(f"/api/library/douyin/{i}",headers=auth).json() for i in range(3)]
    assert list(map(len,batches))==[100,100,2]
    assert len({x["id"] for page in batches for x in page})==202
    assert len(client.get("/api/library/local/0",headers=auth).json())==1


@pytest.mark.asyncio
async def test_codex_combined_review_retries_once_and_anchors_topic(tmp_path, monkeypatch):
    from app.chatgpt_plan import make_review_generator

    gen = make_review_generator(SimpleNamespace(model_provider="codex", CODEX_MODEL="test_fixture",
                                               CODEX_REASONING_EFFORT="provider_default"), tmp_path)
    rows = materials()
    for m in rows:
        m.asset_path = None
        if m.source_kind == "frame":
            path = tmp_path / f"{m.segment_id}.jpg"
            path.write_bytes(b"test_fixture")
            m.asset_path = str(path)
    response = data()
    response["propagation"] = dict(thesis="用动物开场", reuse="用动物吸引关注", tradeoff="开头可能偏离主题",
        unassessed=["retention", "payoff", "interaction"],
        mechanisms=[dict(stage="hook", moment="松鼠出现", audience_response="可能感兴趣",
                         explanation="用动物开场", verification="比较开头留存", segment_ids=[2])])
    calls = []

    async def fake_generate(model, instructions, content, effort):
        assert all(k in instructions for k in ("topic_evidence", "cross_checks", "edit_suggestions"))
        assert sum(x["type"] == "image_url" for x in content) == 2
        calls.append(model)
        payload = copy.deepcopy(response)
        if len(calls) == 1:
            del payload["topic_evidence"]
        return {"text": json.dumps(payload), "usage": {"input_tokens": 5, "output_tokens": 2}}

    monkeypatch.setattr(gen.bridge, "generate", fake_generate)
    draft = await gen.generate_visual(rows)
    result = anchor_insight(draft, "test", "v", rows, "test_fixture")
    assert calls == ["test_fixture"] * 2 and gen.last_run["validation_retries"] == 1
    assert gen.last_run["prompt_tokens"] == 10
    assert result.topic_evidence[1]["evidence"][0]["start_ms"] == 4022
