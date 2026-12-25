"""Offline packaged joint pipeline: synthetic media, seeded ASR, local HTTP model fixture."""

import argparse
import hashlib
import hmac
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import time

import httpx
from pydantic import SecretStr

import smoke_backend as backend

sys.path.insert(0, str(backend.ROOT / "backend"))
from app.database import build_session_factory
from app.media import subprocess_options
from app.models import VideoRecord, TranscriptSegment, VideoAnalysis
from app.pipeline import sha256_file, version_key
from app.runtime_settings import RuntimeSettings, save_runtime_settings
from app.transcription import FasterWhisperTranscriber
from sqlalchemy import select


def run():
    calls = []
    class FixtureModel(BaseHTTPRequestHandler):
        def log_message(self, *_): pass
        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            content = body["messages"][1]["content"]
            assert isinstance(content, list)
            descriptions = [json.loads(item["text"]) for item in content
                            if item["type"] == "text" and item["text"].startswith('{')]
            assert {item["source_kind"] for item in descriptions} == {"asr", "frame"}
            frame = next(item["segment_id"] for item in descriptions if item["source_kind"] == "frame")
            spoken = next(item["segment_id"] for item in descriptions if item["source_kind"] == "asr")
            calls.append(sum(item["type"] == "image_url" for item in content))
            draft = {"summary": "test_fixture联合分析", "summary_segment_ids": [spoken, frame],
                "primary_domain": "测试", "secondary_topics": [], "content_format": "合成素材",
                "key_claims": [], "explicitly_stated_preferences": [], "discussed_entities": [],
                "visual_observations": [{"category": "composition", "text": "合成蓝色画面", "segment_ids": [frame]}]}
            output = json.dumps({"choices": [{"message": {"content": json.dumps(draft)}, "finish_reason": "stop"}],
                "usage": {"prompt_tokens": 10, "completion_tokens": 5}}).encode()
            self.send_response(200); self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(output))); self.end_headers(); self.wfile.write(output)
    server = ThreadingHTTPServer(("127.0.0.1", 0), FixtureModel)
    thread = threading.Thread(target=server.serve_forever, daemon=True); thread.start()
    try:
        with tempfile.TemporaryDirectory(prefix="analyst-joint-offline-") as directory:
            root = Path(directory); data = root / "data"; source = root / "fixture.mp4"
            subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-f", "lavfi", "-i",
                "color=c=blue:s=160x120:r=12:d=3", "-f", "lavfi", "-i", "sine=frequency=440:duration=3",
                "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", str(source)],
                check=True, capture_output=True, **subprocess_options())
            fingerprint = sha256_file(source)
            model_version = FasterWhisperTranscriber("small").model_version
            asr_version = version_key("asr", fingerprint, model_version, "pipeline-m1-v1", "real_model")
            factory, engine = build_session_factory(data)
            with factory.begin() as session:
                video = VideoRecord(platform="local", platform_video_id=fingerprint,
                    author_platform_id="local-file-no-platform-author", title="test_fixture",
                    source_url=f"local://sha256/{fingerprint}", media_path=str(source), media_sha256=fingerprint)
                session.add(video); session.flush(); video_id = video.id
                session.add(TranscriptSegment(video_id=video.id, transcript_version=asr_version,
                    segment_id=0, start_ms=100, end_ms=1900, text="test_fixture原始语音", model_version=model_version))
            save_runtime_settings(data, RuntimeSettings(model_provider="api",
                OPENAI_BASE_URL=f"http://127.0.0.1:{server.server_port}/v1", OPENAI_API_KEY=SecretStr("fixture-local-only-key"),
                OPENAI_MODEL="test_fixture-local-vision", whisper_model="small"), preserve_key=False)
            port = backend.free_port(); token = "joint-offline-fixture-token-123456789"
            process = backend.start_process(str(data), port, token)
            headers = {"X-Analyst-Token": token}; base = f"http://127.0.0.1:{port}/api"
            try:
                backend.wait_ready(port, token)
                response = httpx.post(base + "/local-videos", headers=headers, json={"path": str(source)}, timeout=10)
                assert response.status_code == 201, response.text
                task_id = response.json()["id"]
                for _ in range(200):
                    task = httpx.get(base + "/tasks/" + task_id, headers=headers, timeout=5).json()
                    if task["status"] in {"completed", "failed", "blocked"}: break
                    time.sleep(.1)
                assert task["status"] == "completed", task
                with factory() as session:
                    analysis = session.scalar(select(VideoAnalysis).where(VideoAnalysis.video_id == video_id))
                    assert analysis.result["analysis_basis"] == "multimodal"
                    assert analysis.result["source_transcript_version"] == asr_version
                    version = analysis.transcript_version
                    asset_id = analysis.result["visual_observations"][0]["evidence"][0]["asset_id"]
                subtitles = httpx.get(f"{base}/videos/{video_id}/subtitles/{version}/srt", headers=headers, timeout=5)
                assert subtitles.status_code == 200 and "test_fixture原始语音" in subtitles.json()["content"]
                assert "每秒" not in subtitles.json()["content"]
                expires = int(time.time()) + 300
                signature = hmac.new(token.encode(), f"{asset_id}:{expires}".encode(), hashlib.sha256).hexdigest()
                preview = httpx.get(f"http://127.0.0.1:{port}/media/{asset_id}?expires={expires}&signature={signature}")
                assert preview.status_code == 200 and preview.headers["content-type"] == "image/jpeg"
                assert len(calls) == 1 and calls[0] >= 3
            finally:
                backend.stop_process(process, port, token); engine.dispose()
        return {"test_type": "PACKAGED_JOINT_PIPELINE_OFFLINE_FIXTURE" if backend.EXECUTABLE else "SOURCE_JOINT_PIPELINE_OFFLINE_FIXTURE",
            "provenance": "test_fixture", "real_model_tested": False, "real_asr_inference_tested": False,
            "user_settings_loaded": False, "seeded_asr_reused": True, "one_second_frames_generated": True,
            "local_http_vision_requests": len(calls), "images_received_by_fixture": calls[0],
            "joint_visual_observations_persisted": True, "original_asr_only_subtitle_export": True,
            "local_filename_not_used_as_caption": True,
            "generated_signed_frame_preview": True, "backend_terminated": process.poll() is not None}
    finally:
        server.shutdown(); server.server_close(); thread.join(timeout=5)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--executable", type=Path); parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    backend.EXECUTABLE = args.executable.resolve(strict=True) if args.executable else None
    result = run()
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf8")
    print(json.dumps(result))
