"""Isolated Windows storage-copy/restart smoke; never changes the user pointer."""

import argparse
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import time
import uuid

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'backend'))
from app.database import build_session_factory
from app.models import TaskRecord, VideoRecord
from smoke_desktop import process_alive


def run(executable, output):
    work = ROOT / '.media' / 'storage-desktop-smoke' / uuid.uuid4().hex
    source, parent = work / '旧数据', work / '用户选择位置'
    source.mkdir(parents=True); parent.mkdir()
    media = source / 'media' / 'fixture.mp4'; media.parent.mkdir()
    subprocess.run(['ffmpeg', '-nostdin', '-hide_banner', '-loglevel', 'error', '-y', '-f', 'lavfi', '-i',
                    'color=c=blue:s=128x96:r=4:d=1', '-c:v', 'mpeg4', str(media)],
                   check=True, capture_output=True, creationflags=subprocess.CREATE_NO_WINDOW)
    fingerprint = hashlib.sha256(media.read_bytes()).hexdigest()
    factory, engine = build_session_factory(source)
    with factory.begin() as session:
        video = VideoRecord(platform='test_fixture', platform_video_id='storage-fixture', author_platform_id='fixture',
                            title='合成媒体', source_url='fixture://storage', media_path=str(media), media_sha256=fingerprint)
        session.add(video); session.flush(); video_id = video.id
        session.add(TaskRecord(input_text='fixture', source_url='fixture://original', source_kind='video',
                               max_videos=1, status='completed'))
    engine.dispose()
    first, final = work / 'first.json', work / 'final.json'
    env = {**os.environ, 'ANALYST_SMOKE_DATA_DIR': str(source), 'ANALYST_SMOKE_REPORT': str(final),
           'ANALYST_SMOKE_VIDEO_ID': video_id, 'ANALYST_SMOKE_MIGRATE_PARENT': str(parent),
           'ANALYST_SMOKE_STORAGE_FIRST_REPORT': str(first), 'ANALYST_ENABLE_LIVE': '0'}
    with (work / 'desktop.log').open('wb') as log:
        process = subprocess.Popen([str(executable.resolve()), '--smoke-test'], cwd=ROOT, env=env, stdout=log, stderr=log,
                                   creationflags=subprocess.CREATE_NO_WINDOW)
        try:
            deadline = time.monotonic() + 55
            while time.monotonic() < deadline and not final.is_file():
                time.sleep(.2)
            if not final.is_file():
                raise RuntimeError(f'No final storage report. Inspect {work / "desktop.log"}')
            report = json.loads(final.read_text(encoding='utf8'))
            original = json.loads(first.read_text(encoding='utf8'))
            assert report['ok'] and report['custom_storage_verified'], report
            process.wait(timeout=10)
            for _ in range(40):
                if not process_alive(report['host_pid']) and not process_alive(report['sidecar_pid']):
                    break
                time.sleep(.2)
            assert report['host_pid'] != original['host_pid']
            assert all(not process_alive(pid) for pid in (original['host_pid'], original['sidecar_pid'], report['host_pid'], report['sidecar_pid']))
            destination = parent / 'Douyin Analyst Data'
            pointer = json.loads((source / 'storage-location.json').read_text(encoding='utf8'))
            assert Path(pointer['data_dir']) == destination
            copied_factory, copied_engine = build_session_factory(destination)
            with copied_factory() as session:
                copied_video = session.get(VideoRecord, video_id)
                assert Path(copied_video.media_path).is_relative_to(destination)
                assert hashlib.sha256(Path(copied_video.media_path).read_bytes()).hexdigest() == fingerprint
            copied_engine.dispose()
            assert media.is_file() and (source / 'analyst.sqlite3').is_file()
            result = {'test_type': 'ISOLATED_NATIVE_STORAGE_RESTART', 'custom_directory_loaded_after_restart': True,
                      'original_data_preserved': True, 'native_selection_required': True,
                      'new_and_old_backend_processes_exited': True, 'signed_media_after_restart': report['synthetic_media_range'],
                      'user_default_pointer_touched': False, 'native_folder_dialog_manually_tested': False, 'model_requests': 0}
            output.write_text(json.dumps(result, indent=2) + '\n', encoding='utf8')
            print(json.dumps(result))
        finally:
            if process.poll() is None:
                # This is exclusively the smoke process started above.
                subprocess.run(['taskkill', '/PID', str(process.pid), '/T', '/F'], capture_output=True,
                               creationflags=subprocess.CREATE_NO_WINDOW)


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('executable', type=Path)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    run(args.executable, args.output)
