"""Run the *actual* local Python sidecar as a child process; test loopback HTTP persistence."""

import json
import argparse
import os
import secrets
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parents[1]
EXECUTABLE = None
VIDEO = "https://www.douyin.com/video/7100000000000000002"


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def start_process(data_dir: str, port: int, token: str):
    env = {**os.environ, "ANALYST_DATA_DIR": data_dir, "ANALYST_BACKEND_PORT": str(port),
           "ANALYST_BACKEND_TOKEN": token, "ANALYST_ENABLE_LIVE": "0"}
    command = [str(EXECUTABLE)] if EXECUTABLE else [sys.executable, str(ROOT / "backend" / "sidecar.py")]
    options = {"creationflags": subprocess.CREATE_NO_WINDOW} if os.name == "nt" else {}
    return subprocess.Popen(command, env=env, cwd=ROOT, stdout=subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL, **options)


def wait_ready(port: int, token: str):
    url = f"http://127.0.0.1:{port}/api/health"
    for _ in range(100):
        try:
            answer = httpx.get(url, headers={"X-Analyst-Token": token}, timeout=1)
            if answer.status_code == 200 and answer.json().get("status") == "ok":
                return
        except httpx.HTTPError:
            pass
        time.sleep(.1)
    raise RuntimeError("backend process did not become ready")


def stop_process(process, port, token):
    try:
        httpx.post(f"http://127.0.0.1:{port}/api/shutdown", headers={"X-Analyst-Token": token}, timeout=3)
        process.wait(timeout=5)
        return
    except (httpx.HTTPError, subprocess.TimeoutExpired):
        pass
    if os.name == "nt":
        subprocess.run(["taskkill", "/PID", str(process.pid), "/T", "/F"],
                       capture_output=True, creationflags=subprocess.CREATE_NO_WINDOW)
    else:
        process.terminate()
    try:
        process.wait(timeout=5)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait(timeout=5)


def run():
    token = secrets.token_hex(24)
    port = free_port()
    with tempfile.TemporaryDirectory() as data_dir:
        process = start_process(data_dir, port, token)
        try:
            wait_ready(port, token)
            base = f"http://127.0.0.1:{port}/api"
            assert httpx.get(f"{base}/tasks", timeout=3).status_code == 401
            headers = {"X-Analyst-Token": token}
            fixture_cookie = 'prefs={"volume":0.5}; theme=dark; theme=light; unnamed-fixture; sessionid=fixture-cookie-secret'
            session = httpx.post(f"{base}/douyin/session", headers=headers,
                                 json={"cookie": fixture_cookie}, timeout=5)
            assert session.status_code == 200 and session.json()["cookie_count"] == 5, session.status_code
            assert session.json()["login_marker_present"]
            assert "fixture-cookie-secret" not in session.text
            assert "fixture-cookie-secret" not in (Path(data_dir) / "douyin-session.json").read_text()
            login = httpx.get(f"{base}/douyin/browser-login", headers=headers, timeout=5)
            assert login.status_code == 200 and login.json()["configured"]
            assert login.json()["phase"] == "idle" and "fixture-cookie-secret" not in login.text
            assert httpx.post(f"{base}/douyin/browser-login/start", timeout=3).status_code == 401
            assert httpx.post(f"{base}/douyin/browser-login/finish", headers=headers, timeout=3).status_code == 409
            configuration = {"OPENAI_BASE_URL": "https://example.invalid/v1", "OPENAI_MODEL": "fixture-model",
                             "OPENAI_API_KEY": "fixture-desktop-settings-key", "enable_live": False}
            settings = httpx.post(f"{base}/settings", headers=headers, json=configuration, timeout=5)
            assert settings.status_code == 200 and settings.json()["api_key_configured"], settings.text
            assert "fixture-desktop-settings-key" not in settings.text
            if os.name == "nt":
                assert "fixture-desktop-settings-key" not in (Path(data_dir) / "model-settings.json").read_text()
            # The legacy route deliberately has no visual fallback. This offline
            # silent-import check must not contact the fixture API or any model.
            offline = {**configuration, "OPENAI_API_KEY": None, "model_provider": "chatgpt", "CHATGPT_MODEL": "fixture-model"}
            assert httpx.post(f"{base}/settings", headers=headers, json=offline, timeout=5).status_code == 200
            synthetic = Path(data_dir) / "中文无声视频.mp4"
            subprocess.run(["ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error", "-y", "-f", "lavfi",
                            "-i", "color=c=black:s=128x96:r=4:d=1", "-c:v", "mpeg4", "-metadata",
                            "title=中文标题", str(synthetic)], check=True, capture_output=True,
                           **({"creationflags": subprocess.CREATE_NO_WINDOW} if os.name == "nt" else {}))
            imported = httpx.post(f"{base}/local-videos", headers=headers,
                                  json={"path": str(synthetic)}, timeout=10)
            assert imported.status_code == 201, imported.text
            for _ in range(100):
                local = httpx.get(f"{base}/tasks/{imported.json()['id']}", headers=headers, timeout=3).json()
                if local["status"] in {"completed", "failed", "blocked"}:
                    break
                time.sleep(.05)
            assert local["status"] == "completed" and local["no_speech_count"] == 1, local
            response = httpx.post(f"{base}/tasks", headers=headers, json={"input_text": VIDEO}, timeout=3)
            assert response.status_code == 201, response.text
            task_id = response.json()["id"]
            for _ in range(80):
                task = httpx.get(f"{base}/tasks/{task_id}", headers=headers, timeout=3).json()
                if task["status"] == "blocked":
                    break
                time.sleep(.05)
            assert task["status"] == "blocked" and task["error_code"] == "R0_LIVE_COLLECTION_NOT_VERIFIED", task
            plan = {**configuration, "OPENAI_API_KEY": None, "model_provider": "chatgpt", "CHATGPT_MODEL": "fixture-model"}
            assert httpx.post(f"{base}/settings", headers=headers, json=plan, timeout=5).status_code == 200
            state = httpx.get(f"{base}/chatgpt/status", headers=headers, timeout=15).json()
            assert state == {"status": "disconnected", "sharing": False}, state
            # No account means no remote request. This verifies the bundled Node runtime.
            models = httpx.get(f"{base}/chatgpt/models", headers=headers, timeout=15)
            assert models.status_code == 502 and "sign_in_required" in models.text, models.text
            device = {**plan, "model_provider": "codex", "CODEX_MODEL": "fixture-codex-model", "CODEX_REASONING_EFFORT": "high"}
            assert httpx.post(f"{base}/settings", headers=headers, json=device, timeout=5).status_code == 200
            state = httpx.get(f"{base}/codex/status", headers=headers, timeout=10)
            assert state.json() == {"status": "disconnected", "sharing": False}, state.text
            models = httpx.get(f"{base}/codex/models", headers=headers, timeout=10)
            assert models.status_code == 502 and "设备码" in models.text, models.text
            tested = httpx.post(f"{base}/settings/test", headers=headers, timeout=10)
            assert tested.status_code == 422 and "设备码" in tested.text, tested.text
            check = httpx.post(f"{base}/diagnostics/douyin", headers=headers,
                               json={"input_text": VIDEO}, timeout=50)
            assert check.status_code == 200 and check.json()["steps"][0]["status"] == "passed", check.text
            assert not check.json()["model_called"] and not check.json()["complete"]
            sys.path.insert(0, str(ROOT / "backend"))
            from app.database import build_session_factory
            from app.models import VideoRecord, VisualMaterial, VideoAnalysis
            from app.visual import jpeg_asset
            from app.insights import anchor_insight
            import hmac
            import hashlib
            image, digest = jpeg_asset(synthetic, Path(data_dir) / "visual-fixture", 0)
            factory, engine = build_session_factory(Path(data_dir))
            try:
                with factory.begin() as session:
                    video = VideoRecord(platform="test_fixture", platform_video_id="visual-smoke",
                        author_platform_id="fixture", title="Synthetic image", source_url="fixture://image")
                    session.add(video); session.flush(); visual_video_id = video.id
                    material = VisualMaterial(video_id=video.id, transcript_version="fixture-visual", segment_id=0,
                        source_kind="image", text="Synthetic image", asset_path=str(image), asset_sha256=digest)
                    session.add(material); session.flush(); asset_id = material.id
                    raw = {"summary":"Synthetic image", "summary_segment_ids":[0], "primary_domain":"测试",
                        "secondary_topics":[], "content_format":"合成图片", "key_claims":[],
                        "explicitly_stated_preferences":[], "discussed_entities":[]}
                    insight = anchor_insight(raw, video.id, "fixture-visual", [material], "test_fixture")
                    session.add(VideoAnalysis(video_id=video.id, analysis_version="fixture-analysis",
                        transcript_version="fixture-visual", model_id="fixture", result=insight.model_dump(mode="json")))
            finally:
                engine.dispose()
            evidence = httpx.get(f"{base}/videos/{visual_video_id}/evidence/fixture-visual/0", headers=headers, timeout=5)
            assert evidence.status_code == 200 and evidence.json()["start_ms"] is None
            assert evidence.json()["asset_id"] == asset_id and "asset_path" not in evidence.text
            assert httpx.get(f"{base}/videos/{visual_video_id}/subtitles/fixture-visual/srt", headers=headers, timeout=5).status_code == 409
            expires = int(time.time()) + 300
            signature = hmac.new(token.encode(), f"{asset_id}:{expires}".encode(), hashlib.sha256).hexdigest()
            image_url = f"http://127.0.0.1:{port}/media/{asset_id}?expires={expires}&signature={signature}"
            assert httpx.get(image_url, timeout=5).status_code == 200
        finally:
            stop_process(process, port, token)
        assert process.poll() is not None
        restarted = start_process(data_dir, port, token)
        try:
            wait_ready(port, token)
            saved = httpx.get(f"{base}/tasks/{task_id}", headers=headers, timeout=3)
            assert saved.status_code == 200 and saved.json()["id"] == task_id
            settings = httpx.get(f"{base}/settings", headers=headers, timeout=3)
            assert settings.json()["api_key_configured"] and settings.json()["OPENAI_MODEL"] == "fixture-model"
            assert settings.json()["model_provider"] == "codex" and settings.json()["CODEX_REASONING_EFFORT"] == "high"
            session = httpx.get(f"{base}/douyin/session", headers=headers, timeout=3)
            assert session.json()["configured"] and session.json()["cookie_count"] == 5
            assert "fixture-cookie-secret" not in session.text
            cleared = httpx.post(f"{base}/douyin/session/clear", headers=headers, timeout=3)
            assert cleared.status_code == 200 and not cleared.json()["configured"]
        finally:
            stop_process(restarted, port, token)
        return {
            "type": "PACKAGED_SIDECAR_SMOKE" if EXECUTABLE else "REAL_LOCAL_PYTHON_PROCESS_SMOKE",
            "python": sys.version.split()[0],
            "platform": sys.platform,
            "loopback_health": "passed",
            "invalid_token_rejected": True,
            "persisted_task_after_restart": True,
            "worker_block_status_expected": True,
            "python_child_terminated": process.poll() is not None and restarted.poll() is not None,
            "private_settings_persisted": True,
            "synthetic_chinese_silent_video_imported": True,
            "real_asr_llm_tested": False,
            "tauri_process_lifecycle_tested": False,
            "douyin_live_tested": False,
            "chatgpt_bridge_disconnected_state": "passed",
            "chatgpt_no_account_blocks_without_api_fallback": True,
            "codex_disconnected_blocks_without_network_or_fallback": True,
            "codex_settings_persist_after_restart": True,
            "isolated_collection_probe_without_llm": "passed",
            "synthetic_cookie_import_encryption_restart_clear": "passed",
            "browser_login_preflight_routes_without_launch": "passed",
            "visual_evidence_and_signed_image_fixture": "passed",
            "visual_material_not_exported_as_subtitles": True,
        }


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--executable", type=Path)
    parser.add_argument("--output", type=Path)
    arguments = parser.parse_args()
    EXECUTABLE = arguments.executable.resolve(strict=True) if arguments.executable else None
    report = json.dumps(run(), ensure_ascii=False, indent=2)
    if arguments.output:
        arguments.output.parent.mkdir(parents=True, exist_ok=True)
        arguments.output.write_text(report + "\n", encoding="utf8", newline="\n")
    print(report)
