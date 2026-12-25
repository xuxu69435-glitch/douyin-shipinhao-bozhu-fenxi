"""Synthetic protocol/session/error tests; not real account or model evidence."""
import asyncio
import copy
import json
import sqlite3
import sys
import time

import httpx
import pytest
from sqlalchemy import select

from app import yuanbao, yuanbao_login
from app.database import build_session_factory
from app.models import TaskRecord, VideoRecord, CreatorProfile, VideoAnalysis, TranscriptSegment
from app.job_processor import LiveTaskProcessor
from app.insights import anchor_insight
from app.worker import PrerequisiteMissing, TaskPaused
from app.yuanbao_login import YuanbaoLogin

URL = 'https://weixin.qq.com/sph/Demo0008xx'


def payload():
    return {'parse': {'status': 200, 'text': json.dumps({'code': 0, 'data': {
        'wx_export_id': 'fixture+export/id=', 'author': '合成昵称', 'desc': '合成文案'}})},
        'preview': {'status': 201, 'text': json.dumps({'errCode': 0, 'data': {
            'authorInfo': {'nickname': '合成昵称'}, 'feedInfo': {'mediaType': 4, 'description': '合成文案',
                'createtime': 1700000000, 'videoUrl': 'https://finder.video.qq.com/fixture.mp4?token=private-fixture'}}})}}


def state():
    return {'cookies': [{'domain': '.tencent.com', 'name': n, 'value': 'private-fixture'} for n in ['hy_token', 'hy_user']], 'origins': []}


@pytest.fixture
def vault(monkeypatch):
    monkeypatch.setattr(yuanbao, '_crypt_key', lambda v, decrypt=False: v[::-1])


def test_preview_identity_is_stable_safe_and_does_not_invent_author(tmp_path):
    candidate, streams = yuanbao.preview_candidate(payload(), URL)
    repeated, _ = yuanbao.preview_candidate(payload(), URL + '/')
    assert candidate.platform_video_id == repeated.platform_video_id
    assert candidate.platform_video_id.startswith('preview_') and len(candidate.platform_video_id) == 72
    assert candidate.author_platform_id == '' and candidate.author_name == '合成昵称'
    assert candidate.source_metadata['export_id'] == 'fixture+export/id='
    assert candidate.source_metadata['native_author_id_verified'] is False
    assert candidate.source_metadata['native_work_id_verified'] is False
    assert 'private-fixture' not in repr(candidate) and 'private-fixture' in streams[0]
    factory, engine = build_session_factory(tmp_path)
    try:
        with factory.begin() as s:
            task = TaskRecord(input_text=URL, source_url=URL, source_kind='video', platform='wxchannels', max_videos=1)
            s.add(task); s.flush(); task_id = task.id
        processor = LiveTaskProcessor(factory, tmp_path, object(), object(), object(), platform='wxchannels')
        video_id, assoc = processor.associate(task_id, candidate)
        assert processor.associate(task_id, candidate) == (video_id, assoc)
        with factory() as s:
            assert s.get(VideoRecord, video_id).source_metadata == candidate.source_metadata
            assert not list(s.scalars(select(CreatorProfile)))
    finally:
        engine.dispose()


@pytest.mark.parametrize('change', ['parse_denied','parse_bad','preview_denied','media_host','image','missing_export'])
def test_invalid_preview_is_blocked_without_secret_leak(change):
    value = payload()
    if change == 'parse_denied': value['parse']['status'] = 403
    elif change == 'parse_bad': value['parse']['text'] = 'not json private-fixture'
    elif change == 'preview_denied': value['preview']['status'] = 403
    else:
        if change == 'missing_export':
            parsed = json.loads(value['parse']['text']); parsed['data'].pop('wx_export_id'); value['parse']['text'] = json.dumps(parsed)
        else:
            parsed = json.loads(value['preview']['text'])
            parsed['data']['feedInfo'].update({'mediaType': 2} if change == 'image' else {'videoUrl': 'http://127.0.0.1/private-fixture'})
            value['preview']['text'] = json.dumps(parsed)
    with pytest.raises(PrerequisiteMissing) as error: yuanbao.preview_candidate(value, URL)
    assert 'private-fixture' not in str(error.value)


def test_vault_only_accepts_own_yuanbao_state_and_keeps_previous(tmp_path, vault):
    yuanbao.save_state(tmp_path, state())
    before = yuanbao.state_path(tmp_path).read_bytes()
    assert b'private-fixture' not in before and yuanbao.load_state(tmp_path) == state()
    assert 'private-fixture' not in json.dumps(yuanbao.login_status(tmp_path))
    for bad in ({'cookies': []}, {'cookies': [1]}, {'cookies': state()['cookies'], 'origins': [{'origin':'https://evil.example'}]},
                {'cookies': [{'domain': 'evil.example', 'name':'hy_token','value':'secret'}]}):
        with pytest.raises(ValueError): yuanbao.save_state(tmp_path, bad)
        assert yuanbao.state_path(tmp_path).read_bytes() == before


def test_missing_and_corrupted_session_reports_login_required(tmp_path, vault):
    assert not yuanbao.login_status(tmp_path)['configured']
    with pytest.raises(PrerequisiteMissing): yuanbao.load_state(tmp_path)
    yuanbao.state_path(tmp_path).parent.mkdir()
    yuanbao.state_path(tmp_path).write_bytes(b'broken')
    assert not yuanbao.login_status(tmp_path)['configured']


@pytest.mark.asyncio
async def test_collector_refreshes_only_own_state_and_blocks_profile(tmp_path, vault, monkeypatch):
    response = payload(); response['state'] = state()
    async def resolve(*_): return response
    monkeypatch.setattr(yuanbao, 'resolve', resolve)
    collector = yuanbao.YuanbaoCollector(tmp_path)
    item = await collector.video_detail(URL)
    assert item.source_metadata['collector'] == 'yuanbao'
    assert (await collector.status())['batch_supported'] is False
    with pytest.raises(PrerequisiteMissing, match='单作品'): await collector.author_works('nickname', 10)
    with pytest.raises(ValueError): await collector.video_detail('https://channels.weixin.qq.com/web/pages/feed?oid=1&nid=2')


@pytest.mark.asyncio
@pytest.mark.parametrize('mode', ['success','redirect','oversize','pause'])
async def test_download_limits_and_partial_cleanup(tmp_path, monkeypatch, mode):
    collector = yuanbao.YuanbaoCollector(tmp_path)
    collector._media['handle'] = ('https://finder.video.qq.com/fixture.mp4?token=secret',)
    original = httpx.AsyncClient
    monkeypatch.setattr(yuanbao.httpx, 'AsyncClient', lambda **kw: original(**kw, transport=httpx.MockTransport(
        lambda _: httpx.Response(302 if mode == 'redirect' else 200, content=b'fixture-media', headers={'Location':'http://127.0.0.1/secret'}))))
    monkeypatch.setattr(yuanbao, 'probe_media', lambda _: {})
    destination = tmp_path/'sample.mp4'
    async def check():
        if mode == 'pause': raise TaskPaused()
    if mode == 'success':
        assert (await collector.download('handle', destination, checkpoint=check))['size_bytes'] == 13
        assert destination.read_bytes() == b'fixture-media'
    else:
        with pytest.raises((ValueError, TaskPaused)):
            await collector.download('handle', destination, checkpoint=check, max_bytes=1 if mode == 'oversize' else 200)
        assert not destination.exists()
    assert not destination.with_suffix('.mp4.part').exists()


def test_explicit_login_finish_and_cancel_preserve_previous(tmp_path, vault, monkeypatch):
    helper = tmp_path/'synthetic-login.py'
    helper.write_text("import json,sys\njson.loads(sys.stdin.readline())\nprint(json.dumps({'event':'login_window_ready'}),flush=True)\na=json.loads(sys.stdin.readline())\nif a['action']=='finish': print(json.dumps({'ok':True,'login_marker_checked':True,'state':" + repr(state()) + "}),flush=True)\n", encoding='utf8')
    monkeypatch.setattr(yuanbao_login, 'helper_files', lambda: (sys.executable, helper))
    login = YuanbaoLogin(tmp_path)
    def wait(phase):
        for _ in range(300):
            if login.phase == phase: return
            time.sleep(.01)
        raise AssertionError(login.phase)
    try:
        login.start(); wait('waiting')
        assert not yuanbao.state_path(tmp_path).exists()
        login.finish(); wait('saved')
        before = yuanbao.state_path(tmp_path).read_bytes()
        while login.active(): time.sleep(.01)
        login.start(); wait('waiting'); login.cancel()
        assert yuanbao.state_path(tmp_path).read_bytes() == before
        assert login.phase == 'cancelled'
    finally: login.cancel()


def test_login_routes_require_auth(client, auth):
    assert client.get('/api/wxchannels/yuanbao-login').status_code == 401
    assert client.post('/api/wxchannels/yuanbao-login/start').status_code == 401
    assert client.post('/api/wxchannels/yuanbao-login/finish', headers=auth).status_code == 409
    assert not client.get('/api/wxchannels/yuanbao-login', headers=auth).json()['configured']


def test_legacy_metadata_migration_preserves_rows(tmp_path):
    factory, engine = build_session_factory(tmp_path)
    with factory.begin() as s:
        video = VideoRecord(platform='douyin', platform_video_id='12345678', author_platform_id='author', source_url='source')
        s.add(video); s.flush(); identity = video.id
    engine.dispose()
    with sqlite3.connect(tmp_path/'analyst.sqlite3') as c: c.execute('ALTER TABLE videos DROP COLUMN source_metadata')
    factory, engine = build_session_factory(tmp_path)
    try:
        with factory() as s:
            assert s.get(VideoRecord, identity).source_metadata == {}
            assert s.get(VideoRecord, identity).author_platform_id == 'author'
    finally: engine.dispose()


def test_single_video_export_keeps_selected_version_and_checks_evidence(client, auth):
    factory = client.app.state.session_factory
    with factory.begin() as s:
        candidate,_ = yuanbao.preview_candidate(payload(), URL)
        video = VideoRecord(platform='wxchannels', platform_video_id=candidate.platform_video_id,
            author_platform_id='', title='合成文案', source_url=URL, source_metadata=candidate.source_metadata)
        s.add(video);s.flush(); video_id=video.id
        part = TranscriptSegment(video_id=video_id, transcript_version='fixture', segment_id=0,
            start_ms=0, end_ms=1000, text='合成字幕', model_version='test_fixture')
        s.add(part);s.flush()
        raw={'summary':'合成摘要','summary_segment_ids':[0],'primary_domain':'测试','secondary_topics':[],
            'content_format':'合成','key_claims':[],'explicitly_stated_preferences':[]}
        result=anchor_insight(raw, video_id, 'fixture', [part], 'test_fixture').model_dump()
        row=VideoAnalysis(video_id=video_id, analysis_version='version-a', transcript_version='fixture', model_id='test_fixture', result=result)
        s.add(row);s.flush(); analysis_id=row.id
    base=f'/api/videos/{video_id}/analyses/version-a/export'
    assert client.get(base+'/json').status_code == 401
    exported=client.get(base+'/json',headers=auth).json()
    report=json.loads(exported['content'])
    assert report['analysis_version']=='version-a' and report['scope']=='single_video'
    assert report['author_platform_id'] is None and report['materials'][0]['text']=='合成字幕'
    assert 'media_path' not in exported['content']
    md=client.get(base+'/md',headers=auth).json()['content']
    assert '原生作品ID' in md and '合成字幕' in md and 'version-a' in md
    with factory.begin() as s:
        row=s.get(VideoAnalysis,analysis_id); bad=copy.deepcopy(row.result)
        bad['summary_evidence'][0]['segment_id']=99;row.result=bad
    assert client.get(base+'/json',headers=auth).status_code == 409
