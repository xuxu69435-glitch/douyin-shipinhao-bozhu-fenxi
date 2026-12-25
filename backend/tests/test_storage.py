"""Storage migration uses only saved fixture data; no network or model requests."""

from concurrent.futures import ThreadPoolExecutor
import copy
import json
from pathlib import Path
import sqlite3
import threading

from fastapi.testclient import TestClient
import pytest
from sqlalchemy import select

from app.database import build_session_factory
from app.evidence import assert_analysis_integrity, assert_report_integrity
from app.main import create_app
from app.models import CreatorReport, TaskRecord, VideoAnalysis, VideoRecord, VisualMaterial
from app.storage import DATA_FOLDER, POINTER_FILE, copy_data_directory
from test_history_import import history  # Shared synthetic MP4, ASR, picture and report fixture.


def test_directory_copy_preserves_history_credentials_and_independent_evidence(history, tmp_path):
    source, _, task_id, video_id, _, _, _ = history
    (source / 'models/small').mkdir(parents=True)
    (source / 'models/small/fixture.weights').write_bytes(b'fixture model')
    (source / 'fixture-cookie.txt').write_text('fixture=only-for-tests', encoding='utf8')
    settings = {'protected_api_key': 'opaque-test-fixture', 'whisper_model': str(source / 'models/small'),
                'cookie_file': str(source / 'fixture-cookie.txt')}
    (source / 'model-settings.json').write_text(json.dumps(settings), encoding='utf8')
    (source / 'codex').mkdir()
    (source / 'codex/credentials.dpapi').write_bytes(b'test_fixture: opaque encrypted credential')
    (source / 'EBWebView').mkdir()
    (source / 'EBWebView/cache').write_bytes(b'UI cache is not analysis data')
    (source / POINTER_FILE).write_text('{}', encoding='utf8')
    factory, engine = build_session_factory(source)
    with factory.begin() as session:
        local = TaskRecord(input_text=str(source / 'fixture.mp4'), source_url='original.mp4', source_kind='local',
                           max_videos=1, status='paused')
        session.add(local); session.flush(); local_id = local.id
        before = dict(session.execute(select(TaskRecord.__table__).where(TaskRecord.id == task_id)).mappings().one())
    engine.dispose()
    destination = tmp_path / DATA_FOLDER
    result = copy_data_directory(source, destination)
    assert result['evidence_verified'] and result['source_preserved'] and result['model_requests'] == 0
    assert not (destination / 'EBWebView').exists() and not (destination / POINTER_FILE).exists()
    assert (destination / 'codex/credentials.dpapi').read_bytes() == (source / 'codex/credentials.dpapi').read_bytes()
    copied = json.loads((destination / 'model-settings.json').read_text(encoding='utf8'))
    assert copied['protected_api_key'] == settings['protected_api_key']
    assert copied['whisper_model'] == str(destination / 'models/small')
    assert copied['cookie_file'] == str(destination / 'fixture-cookie.txt')
    assert json.loads((source / 'model-settings.json').read_text(encoding='utf8')) == settings
    source.rename(source.with_name('source-offline'))
    factory, engine = build_session_factory(destination)
    try:
        with factory() as session:
            assert dict(session.execute(select(TaskRecord.__table__).where(TaskRecord.id == task_id)).mappings().one()) == before
            assert session.get(TaskRecord, local_id).input_text == str(destination / 'fixture.mp4')
            assert Path(session.get(VideoRecord, video_id).media_path).is_relative_to(destination)
            assert all(Path(row.asset_path).is_relative_to(destination) for row in session.scalars(
                select(VisualMaterial).where(VisualMaterial.asset_path.is_not(None))))
            assert_analysis_integrity(session, session.scalar(select(VideoAnalysis)))
            assert_report_integrity(session, session.scalar(select(CreatorReport)).result)
    finally:
        engine.dispose()


def test_directory_copy_rejects_conflicts_nested_paths_and_active_work(history, tmp_path):
    source, _, task_id, _, _, _, _ = history
    destination = tmp_path / DATA_FOLDER
    destination.mkdir(); (destination / 'user-file').write_text('preserve')
    with pytest.raises(ValueError, match='已有数据'):
        copy_data_directory(source, destination)
    assert (destination / 'user-file').read_text() == 'preserve'
    (source / 'nested').mkdir()
    with pytest.raises(ValueError, match='互相包含'):
        copy_data_directory(source, source / 'nested' / DATA_FOLDER)
    with sqlite3.connect(source / 'analyst.sqlite3') as db:
        db.execute("update tasks set status='queued' where id=?", (task_id,))
    parent = tmp_path / 'selected'; parent.mkdir()
    with pytest.raises(ValueError, match='排队'):
        copy_data_directory(source, parent / DATA_FOLDER)
    assert list(parent.iterdir()) == []


@pytest.mark.parametrize('broken', ['media_hash', 'report_reference'])
def test_directory_copy_rolls_back_before_or_after_publish_on_invalid_evidence(history, tmp_path, broken):
    source, _, _, _, _, _, _ = history
    if broken == 'media_hash':
        (source / 'fixture.mp4').write_bytes(b'tampered fixture video')
    else:
        factory, engine = build_session_factory(source)
        with factory.begin() as session:
            row = session.scalar(select(CreatorReport))
            result = copy.deepcopy(row.result)
            result['main_directions'][0]['evidence'][0]['analysis_version'] = 'missing'
            row.result = result
        engine.dispose()
    with pytest.raises(ValueError):
        copy_data_directory(source, tmp_path / DATA_FOLDER)
    assert not (tmp_path / DATA_FOLDER).exists()
    assert not list(tmp_path.glob('.douyin-migration-*'))
    assert (source / 'analyst.sqlite3').is_file()


def test_migration_api_quiesces_and_freezes_writes_without_blocking_normal_concurrency(history, tmp_path, monkeypatch):
    source, _, _, _, _, _, _ = history
    entered, release = threading.Event(), threading.Event()
    def copying(*_):
        entered.set()
        assert release.wait(timeout=10)
        return {'evidence_verified': True, 'model_requests': 0}
    monkeypatch.setattr('app.storage.copy_data_directory', copying)
    token = 'test-fixture-storage-token-123456789'
    headers = {'X-Analyst-Token': token}
    app = create_app(source, token)
    with TestClient(app) as client, ThreadPoolExecutor() as pool:
        future = pool.submit(client.post, '/api/storage/migrate', headers=headers,
                             json={'destination': str(tmp_path / DATA_FOLDER)})
        assert entered.wait(timeout=5)
        try:
            assert client.post('/api/tasks', headers=headers, json={'input_text': 'fixture'}).status_code == 409
            assert client.get('/api/codex/models', headers=headers).status_code == 409
            assert client.get('/api/health', headers=headers).status_code == 200
            assert client.post('/api/storage/abort', headers=headers).status_code == 409
            assert client.post('/api/storage/migrate', headers=headers, json={'destination': 'fixture'}).status_code == 409
        finally:
            release.set()
        assert future.result(timeout=10).status_code == 200
        assert client.get('/api/tasks', headers=headers).status_code == 409
        assert client.post('/api/storage/abort', headers=headers).status_code == 200
        assert client.get('/api/tasks', headers=headers).status_code == 200


def test_failed_migration_releases_gate_and_does_not_create_destination(history, tmp_path):
    source, _, _, _, _, _, _ = history
    token = 'test-fixture-storage-token-123456789'
    headers = {'X-Analyst-Token': token}
    with TestClient(create_app(source, token)) as client:
        response = client.post('/api/storage/migrate', headers=headers, json={'destination': str(tmp_path / 'not-app-owned')})
        assert response.status_code == 409
        assert client.get('/api/tasks', headers=headers).status_code == 200
    assert not (tmp_path / 'not-app-owned').exists()
