import json
import sys
import time

import pytest

from app import browser_login, douyin_session
from app.browser_login import BrowserLogin


@pytest.fixture
def fake_bridge(tmp_path, monkeypatch):
    script = tmp_path / 'fixture-login.py'
    script.write_text('''import json,sys
json.loads(sys.stdin.readline())
print(json.dumps({'event':'login_window_ready'}),flush=True)
action=json.loads(sys.stdin.readline()).get('action')
if action=='finish':
    print(json.dumps({'ok':True,'result':{'login_marker_checked':True,'cookie':'sessionid=synthetic-private'}}),flush=True)
else:
    print(json.dumps({'ok':False,'error':'login_cancelled'}),flush=True)
''', encoding='utf8')
    monkeypatch.setattr(browser_login, 'browser_bridge_files', lambda: (sys.executable, script))
    monkeypatch.setattr(douyin_session, '_crypt_key', lambda value, decrypt=False: value[::-1])


def wait_phase(login, phase):
    for _ in range(200):
        if login.phase == phase:
            return
        time.sleep(.01)
    raise AssertionError(f'Expected {phase}, received {login.phase}')


def test_login_private_pipe_saves_only_after_explicit_finish(tmp_path, fake_bridge):
    login = BrowserLogin(tmp_path)
    try:
        login.start()
        wait_phase(login, 'waiting')
        assert not login.status()['configured']
        login.finish()
        wait_phase(login, 'saved')
        assert douyin_session.load_cookie(tmp_path) == 'sessionid=synthetic-private'
        assert 'synthetic-private' not in json.dumps(login.status())
        assert 'synthetic-private' not in (tmp_path / douyin_session.SESSION_FILENAME).read_text()
    finally:
        login.cancel()


def test_cancelling_login_preserves_existing_state(tmp_path, fake_bridge):
    douyin_session.save_session(tmp_path, 'sessionid=previous-fixture')
    before = (tmp_path / douyin_session.SESSION_FILENAME).read_bytes()
    login = BrowserLogin(tmp_path)
    login.start()
    wait_phase(login, 'waiting')
    process = login._process
    login.cancel()
    assert process.poll() is not None
    assert (tmp_path / douyin_session.SESSION_FILENAME).read_bytes() == before
    assert login.phase == 'cancelled'


def test_login_routes_require_desktop_auth_and_pending_window(client, auth):
    assert client.get('/api/douyin/browser-login').status_code == 401
    assert client.post('/api/douyin/browser-login/start').status_code == 401
    state = client.get('/api/douyin/browser-login', headers=auth).json()
    assert not state['configured'] and 'cookie' not in state
    assert client.post('/api/douyin/browser-login/finish', headers=auth).status_code == 409


def test_task_and_probe_wait_for_login_completion(client, auth, monkeypatch):
    monkeypatch.setattr(BrowserLogin, 'active', lambda self: True)
    created = client.post('/api/tasks', headers=auth, json={
        'input_text':'https://www.douyin.com/user/MS4wfixture12345', 'max_videos':10})
    assert created.status_code == 201
    for _ in range(100):
        task = client.get(f"/api/tasks/{created.json()['id']}", headers=auth).json()
        if task['status'] == 'blocked': break
        time.sleep(.02)
    assert task['error_code'] == 'DOUYIN_LOGIN_IN_PROGRESS'
    check = client.post('/api/diagnostics/douyin', headers=auth, json={
        'input_text':'https://www.douyin.com/video/7100000000000000004'})
    assert check.status_code == 409
