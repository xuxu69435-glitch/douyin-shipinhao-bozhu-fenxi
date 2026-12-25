"""Synthetic fixtures only. No login, service or user media."""
import asyncio
from xml.etree import ElementTree
import json
import time
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from app import experiment as ex
from app.main import create_app
from app.models import TaskRecord, TaskVideoRecord, VideoRecord, VideoAnalysis
from app.soundtrack import classify
from app.transcription import AsrSegment


def test_screen_mixed_and_music_only():
    seg = AsrSegment(0, 0, 1440, "甲乙丙", ((0,480,"甲"),(480,960,"乙"),(960,1440,"丙")))
    clean, p = classify([(.8,.1,.1,0), (.1,0,.8,0), (.5,.9,0,.6)],1440,[seg])
    assert [s.text for s in clean] == ["甲","丙"]
    assert [s.segment_id for s in clean] == [0,1]
    assert p["excluded"] == [[480,960]] and seg.text == "甲乙丙"
    assert p["music_ms"] == p["speech_ms"] == 960
    assert p["mixed_ms"] == p["singing_ms"] == p["instrument_ms"] == 480


def test_partial_hop_and_fallback():
    raw = [AsrSegment(0,0,800,"语段")]
    clean, p = classify([(0,0,0,.8),(.8,.8,0,0)],800,raw)
    assert p["excluded"] == [[0,800]] and not clean
    assert p["mixed_ms"] == 320 and p["music_ms"] == 800
    clean,_ = classify([(.3,.95,.9,0)],480,raw)
    assert clean == raw
    assert classify([],0,[])[1]["spans"] == []


def test_paired_counts_and_exact():
    def row(a,m):
        return {"A":{"hit":a},"M":{"hit":m},"F":{"hit":a}}
    assert ex.paired([])["AM"]["pp"] is None
    assert ex.paired([row(False,True)]*6)["AM"]["p_exact"] == .03125
    s = ex.paired([row(False,True)]*2+[row(True,False),row(True,True),row(False,False)])
    assert s["AM"] == dict(gain=2,loss=1,both=1,neither=1,pp=20.,p_exact=1.)


def test_no_answer_leak_and_reject_invalid():
    calls=[]
    async def send(prompt,parts):
        calls.append(parts)
        return {"text":'{"choice":true}'}
    async def check():
        pass
    g = SimpleNamespace(_send=send)
    answer = asyncio.run(ex.predict(g,["x","y"],[],[],1,check))
    assert not answer["hit"] and not calls
    with pytest.raises(RuntimeError):
        asyncio.run(ex.predict(g,["x","y"],["z"],[],1,check))
    assert len(calls)==2
    assert set(json.loads(calls[0][0]["text"]))=={"转写","候选"}


def test_study_endpoint_and_resume(tmp_path,monkeypatch):
    url="https://www.douyin.com/user/MS4wLjABAAAA_TESTxyz123"
    auth={"X-Analyst-Token":"test_fixture-test_fixture"}
    attempts=[]
    async def send(prompt,parts):
        attempts.append(len(parts))
        if len(attempts)==2:
            raise RuntimeError("test_fixture private detail")
        return {"text":'{"choice":1}'}
    cfg=SimpleNamespace(whisper_model="test_fixture",model_provider="test_fixture")
    generator=SimpleNamespace(_send=send,model="test_fixture",cache_identity="test_fixture",supports_visual=True)
    monkeypatch.setattr(ex,"make_generator",lambda *args:generator)
    def prepare(*args):
        return {"A":["甲"],"F":["甲"]},["test_fixture"],[0],classify([],0,[AsrSegment(0,0,10,"甲")])[1]
    monkeypatch.setattr(ex,"prepare",prepare)
    async def process(key,control):
        await ex.run_experiment(key,control,app.state.session_factory,tmp_path,cfg)
    app=create_app(tmp_path,auth["X-Analyst-Token"],processor=process)
    with app.state.session_factory.begin() as db:
        t=TaskRecord(input_text=url,source_url=url,platform="douyin",max_videos=3,source_kind="profile",status="completed")
        db.add(t)
        db.flush()
        for i,title in enumerate(["甲#话题","乙","乙#重复"]):
            f=tmp_path/str(i)
            f.write_text(str(i))
            v=VideoRecord(platform_video_id=str(i),author_platform_id="test_fixture",source_url=url,
                          media_path=str(f),media_sha256=str(i),title=title)
            db.add(v)
            db.flush()
            db.add(TaskVideoRecord(task_id=t.id,video_id=v.id,result_version="test_fixture",status="completed"))
            db.add(VideoAnalysis(video_id=v.id,analysis_version="test_fixture",model_id="test_fixture",
                transcript_version="test_fixture",result=dict(provenance="real_model",
                source_media_sha256=str(i),visual_sample_count=1)))
    with TestClient(app,headers=auth) as client:
        res=client.post("/api/study",json={"links":[url,url]})
        assert res.status_code==200
        key=res.json()["id"]
        path="/api/study/"+key
        def wait():
            for _ in range(150):
                d=client.get(path).json()
                if d["status"] not in ["running","queued"]:
                    return d
                time.sleep(.02)
            raise AssertionError("test_fixture timeout")
        blocked=wait()
        assert blocked["status"]=="blocked" and "private" not in blocked["error"]
        assert client.get(path+"/export/csv").status_code==409
        assert client.post("/api/tasks/"+key+"/resume").status_code==200
        doc=wait()
        assert doc["status"]=="completed" and doc["done"]==2
        assert len(attempts)==5
        assert len(doc["excluded"])==4 and doc["stats"]["all"]["n"]==2
        for s in doc["samples"]:
            assert doc["samples"][s["options"][s["answer"]-1]]["code"]==s["code"]
        assert len(client.get(path+"/export/csv").json()["content"].splitlines())==7
        md = client.get(path+"/export/md").json()["content"]
        assert "McNemar" in md and "音轨构成" in md
        svg = client.get(path+"/export/svg").json()["content"]
        assert "原始语音" in svg and url not in svg
        assert ElementTree.fromstring(svg).tag == "{http://www.w3.org/2000/svg}svg"
        assert json.loads(client.get(path+"/export/json").json()["content"])["id"]==key
        assert len(client.get("/api/tasks").json())==1
