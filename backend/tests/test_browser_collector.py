import pytest

from app.browser_collector import BrowserCollector, browser_candidate
from app.collector import CollectorError
from app.worker import PrerequisiteMissing


def raw(identity, author='MS4wfixture'):
    return {'aweme_id': str(identity), 'desc': 'fixture', 'author': {'sec_uid': author},
            'video': {'play_addr': {'url_list': [
                'https://www.douyin.com/aweme/v1/play/?fixture', 'https://v3.douyinvod.com/fixture.mp4']}}}


def test_browser_media_uses_actual_permitted_cdn():
    item = raw(7100000000000000004)
    item['author']['nickname'] = ' 合成博主 🐧 '
    candidate = browser_candidate(item)
    assert candidate.media_url == 'https://v3.douyinvod.com/fixture.mp4'
    assert candidate.author_platform_id == 'MS4wfixture'
    assert candidate.author_name == '合成博主 🐧'
    assert browser_candidate(raw(7100000000000000004)).author_name == ''
    item['author']['nickname'] = {'untrusted': 'not a name'}
    assert browser_candidate(item).author_name == ''
    with pytest.raises(CollectorError):
        browser_candidate({'aweme_id': '7100000000000000004'})


@pytest.mark.asyncio
async def test_observed_pages_deduplicate_and_respect_limit(monkeypatch):
    async def request(self, url, limit):
        assert limit == 30
        return {'pages': [
            {'request_cursor': '0', 'max_cursor': 20, 'aweme_list': [raw(7000000000000000000+i) for i in range(20)]},
            {'request_cursor': '20', 'max_cursor': 40, 'aweme_list': [raw(7000000000000000000+i) for i in range(19, 40)]}],
            'stop_reason': 'limit_reached'}
    monkeypatch.setattr(BrowserCollector, '_request', request)
    works = await BrowserCollector().author_works('MS4wfixture', 30)
    assert len(works.videos) == 30 and works.second_page_new_ids == 10
    assert works.second_page_sample.platform_video_id == '7000000000000000020'


@pytest.mark.asyncio
async def test_browser_other_author_is_not_attributed(monkeypatch):
    async def request(*args):
        return {'pages':[{'aweme_list':[raw(7100000000000000004, 'MS4wother')]}]}
    monkeypatch.setattr(BrowserCollector, '_request', request)
    with pytest.raises(CollectorError, match='其他作者'):
        await BrowserCollector().author_works('MS4wfixture', 10)


@pytest.mark.asyncio
async def test_browser_video_identity_must_match_input(monkeypatch):
    async def request(*args):
        return {'detail':raw(7100000000000000005)}
    monkeypatch.setattr(BrowserCollector, '_request', request)
    with pytest.raises(CollectorError, match='ID'):
        await BrowserCollector().video_detail('https://www.douyin.com/video/7100000000000000004')


@pytest.mark.asyncio
async def test_interrupted_bridge_terminates_its_own_process(tmp_path, monkeypatch):
    import asyncio
    import subprocess
    import sys
    from app import browser_collector
    script = tmp_path / 'synthetic-slow-bridge.py'
    script.write_text('import time\ntime.sleep(60)\n', encoding='utf8')
    monkeypatch.setattr(browser_collector, 'browser_bridge_files', lambda: (sys.executable, script))
    original = subprocess.Popen
    children = []
    def start(*args, **kwargs):
        child = original(*args, **kwargs)
        children.append(child)
        return child
    monkeypatch.setattr(subprocess, 'Popen', start)
    task = asyncio.create_task(BrowserCollector()._request('https://www.douyin.com/video/7100000000000000004', 10))
    await asyncio.sleep(.2)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert children and children[0].poll() is not None


@pytest.mark.asyncio
async def test_background_collection_requires_login_before_launch(monkeypatch):
    from app import browser_collector
    def forbidden(*args, **kwargs):
        raise AssertionError('A browser must not open without prepared login')
    monkeypatch.setattr(browser_collector.subprocess, 'Popen', forbidden)
    with pytest.raises(PrerequisiteMissing) as error:
        await BrowserCollector(background=True)._request('https://www.douyin.com/video/7100000000000000004', 10)
    assert error.value.code == 'DOUYIN_LOGIN_REQUIRED'


@pytest.mark.asyncio
@pytest.mark.parametrize('reason,expected', [('browser_login_or_verification_required','DOUYIN_RELOGIN_REQUIRED'),
                                          ('browser_content_unavailable','DOUYIN_CONTENT_UNAVAILABLE')])
async def test_background_verification_failure_is_recoverable(monkeypatch, reason, expected):
    from app import browser_collector
    class Process:
        def poll(self): return 0
        def communicate(self, *args, **kwargs):
            import json
            return (json.dumps({'ok':False,'error':reason})+'\n').encode(), b''
    monkeypatch.setattr(browser_collector.subprocess, 'Popen', lambda *args, **kwargs: Process())
    with pytest.raises(PrerequisiteMissing) as error:
        await BrowserCollector('sessionid=fixture', background=True)._request('https://www.douyin.com/video/7100000000000000004', 10)
    assert error.value.code == expected
