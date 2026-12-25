"""Offline study fixtures. These are never participant data."""
import csv
import importlib.util
import json
from pathlib import Path

import pytest


spec = importlib.util.spec_from_file_location("study", Path(__file__).parents[2] / "scripts" / "study.py")
study = importlib.util.module_from_spec(spec)
spec.loader.exec_module(study)


def rating(**kw):
    row = dict.fromkeys(study.RATING, "")
    row.update(sample="V001", arm="all", reviewer="R1", observation="Q1", support="supported")
    return {**row, **kw}


def test_ratings_handle_partial_agreement_missing_scores_and_pilot():
    rows = [rating(true_ms="0", found_ms="1000", specificity="4"),
            rating(reviewer="R2"), rating(observation="Q2", support="unsupported"),
            rating(observation="Q2", reviewer="R2", support="partial"),
            rating(arm="still_pilot", support="unrated", locating="on", seconds="2.5", correct="0"),
            rating(arm="still_pilot", support="unrated", locating="off", seconds="9", correct="1"),
            rating(reviewer="", observation="", support="")]
    result = study.ratings(rows)
    full, manual, assisted = result["groups"]
    assert full["rows"] == 4 and full["fully_supported"] == 0.5
    assert full["within_1s"] == 1 and full["error_n"] == 1 and full["specificity_n"] == 1
    assert manual["seconds"] == 9 and assisted["correct"] == 0
    assert assisted["fully_supported"] is None and assisted["within_1s"] is None
    assert result["two_rater_agreement"] == [
        {"reviewers": ("R1", "R2"), "paired": 2, "observed": 0.5, "kappa": 0.3333}]


def test_exclude_bad_scores_and_duplicate_observations():
    for change in ({"seconds":"nan"}, {"true_ms":"0"}, {"correct":"2"}, {"completeness":"1.2"},
                   {"support":"maybe"}, {"reviewer":""}, {"seconds":"-3"}):
        with pytest.raises(ValueError):
            study.ratings([rating(**change)])
    with pytest.raises(ValueError, match="重复评分"):
        study.ratings([rating(), rating()])


def test_annotation_totals_use_final_verdict_only(tmp_path):
    file = tmp_path / "test_fixture.json"
    doc = dict(schema="verification-v1", video_id="v", analysis_version="a",
               observations=[dict(latest=x and {"verdict":x}) for x in
                             ("supported", "unsupported", "partial", "corrected", None)],
               history=[{"verdict":"supported"}])
    file.write_text(json.dumps(doc))
    counts = study.annotations([file])
    assert counts["rated"] == 3 and counts["fully_supported"] == 0.3333
    assert counts["latest"]["unrated"] == 1
    with pytest.raises(ValueError):
        study.annotations([file, file])


def test_plan_filters_arms_and_rejects_other_versions(tmp_path):
    file = tmp_path / "fixture.json"
    materials = [dict(segment_id=i, start_ms=t, end_ms=None, source_kind=k, text=s)
                 for i, (t,k,s) in enumerate([(None,"caption","标题"), (0,"asr","测试"),
                                              (0,"frame","每秒基础帧"), (500,"frame","连续帧")])]
    ref = dict(video_id="v", transcript_version="t", **materials[2])
    doc = dict(scope="single_video", video_id="v", transcript_version="t", analysis_version="a",
               materials=materials, analysis={"summary_evidence":[ref]})
    file.write_text(json.dumps(doc))
    out = tmp_path / "frozen"
    assert study.plan([file], out)["models_called"] is False
    groups = study.read(out / "V001.json")["available_groups"]
    assert groups == dict(speech=[1], speech_caption=[0,1], speech_frames=[1,2,3],
                          all=[0,1,2,3], base_frames=[0,1,2])
    ref["transcript_version"] = "other"
    file.write_text(json.dumps(doc))
    with pytest.raises(ValueError, match="原始引用无效"):
        study.plan([file], tmp_path / "rejected")


def test_inventory_skips_duplicate_long_and_unchecked_works(tmp_path):
    source = tmp_path / "test-analysis.json"
    v = dict(evidence_revalidated=True, platform_video_id="id", analysis_basis="multimodal",
             sampling=dict(duration_seconds=50, base_frames=50, selected_frames=90))
    source.write_text(json.dumps(dict(videos=[v,v,dict(v,platform_video_id="long",
        sampling=dict(duration_seconds=181)),dict(v, platform_video_id="skip", evidence_revalidated=False)])))
    out = tmp_path / "candidates.csv"
    assert study.inventory(tmp_path,out)["unique_works"] == 2
    with out.open(encoding="utf-8-sig") as stream:
        rows = list(csv.DictReader(stream))
    assert len(rows) == 1 and rows[0]["authorized"] == "" and "platform_video_id" not in rows[0]
    with pytest.raises(FileExistsError):
        study.inventory(tmp_path,out)


def test_coverage_excludes_incomplete_works_and_repeated_events():
    row = dict.fromkeys(study.EVENT_FIELDS, "")
    row.update(sample="S1",event="E1",start_ms="0",end_ms="1200",description="举杯",speech="1",all="1")
    second = dict(row,event="E2",description="放下",speech="",all="0")
    values = study.event_coverage([row, second])
    assert values["registered_events"] == 2
    groups = {item["arm"]:item for item in values["groups"]}
    assert groups["all"]["coverage"] == 0.5
    assert groups["speech"]["coverage"] is None and groups["speech"]["incomplete"] == 1
    with pytest.raises(ValueError):
        study.event_coverage([row, row])


def test_cer_normalization_and_empty_recognition():
    a = dict(sample="S1", reference="欢迎，Ａ！", hypothesis="欢 迎 a")
    b = dict(sample="S2", reference="看红花", hypothesis="看蓝花呀")
    c = dict(sample="S3", reference="好", hypothesis="")
    assert study.transcript_error([a,b,c]) == dict(samples=3, reference_chars=7, edits=3, cer=0.4286)
    with pytest.raises(ValueError):
        study.transcript_error([dict(a, reference="。")])
