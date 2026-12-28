"""Offline test_fixture: synthetic media, seeded or loopback ASR and loopback analysis."""

import argparse
import hashlib
import hmac
from email.parser import BytesParser
from email.policy import default
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from io import BytesIO
import json
import os
from pathlib import Path
import secrets
import subprocess
import sys
import tempfile
import threading
import time
from unittest.mock import patch
import wave

import httpx
from pydantic import SecretStr

import smoke_backend as backend

sys.path.insert(0, str(backend.ROOT / "backend"))
from app import soundtrack, subtitle_track
from app.database import build_session_factory
from app.evidence import assert_analysis_integrity, segments_for_version
from app.media import subprocess_options
from app.models import VideoRecord, TranscriptSegment, VideoAnalysis
from app.pipeline import sha256_file, version_key
from app.runtime_settings import RuntimeSettings, save_runtime_settings
from app.resources import configured_transcriber
from sqlalchemy import select


MODEL = "test_fixture-local-vision"
TEXT = "test_fixture原始语音"
SUMMARY = "test_fixture联合分析"


def validate_upload(content_type, body, probe, seconds):
    message = BytesParser(policy=default).parsebytes(
        f"Content-Type: {content_type}\r\nMIME-Version: 1.0\r\n\r\n".encode() + body)
    assert message.get_content_type() == "multipart/form-data"
    fields = {}
    files = []
    for part in message.iter_parts():
        name = part.get_param("name", header="content-disposition")
        if name == "file":
            assert part.get_filename() == "audio.wav" and part.get_content_type() == "audio/wav"
            files.append(part.get_payload(decode=True))
        else:
            fields.setdefault(name, []).append(part.get_payload(decode=True).decode())
    assert fields == {"model": [MODEL], "response_format": ["verbose_json"],
                      "timestamp_granularities[]": ["segment", "word"]}
    assert len(files) == 1
    with wave.open(BytesIO(files[0]), "rb") as audio:
        assert (audio.getframerate(), audio.getsampwidth(), audio.getnchannels()) == (16000, 2, 1)
        frames = audio.getnframes()
        # AAC decoding can add a short silent padding tail.
        assert frames == 16000 if probe else seconds * 16000 <= frames <= seconds * 16000 + 2000
        pcm = audio.readframes(frames)
        assert len(pcm) == frames * 2 and not any(pcm)
    return frames


def run(api_asr=False, low_memory=False):
    seconds, size = (60, "1280x720") if low_memory else (3, "160x120")
    calls = []
    uploads = []
    api_key = secrets.token_hex(18)

    class FixtureModel(BaseHTTPRequestHandler):
        def log_message(self, *_): pass
        def do_POST(self):
            assert self.headers.get("Authorization") == "Bearer " + api_key
            assert "Cookie" not in self.headers and "X-Analyst-Token" not in self.headers
            data = self.rfile.read(int(self.headers["Content-Length"]))
            if self.path == "/v1/audio/transcriptions":
                assert api_asr and len(uploads) < 2
                probe = not uploads
                uploads.append(validate_upload(self.headers["Content-Type"], data, probe, seconds))
                segments = [] if probe else [{"start": 0.1, "end": 1.9, "text": TEXT}]
                self.reply(json.dumps({"segments": segments}).encode())
                return
            assert self.path == "/v1/chat/completions"
            body = json.loads(data)
            assert body["model"] == MODEL and body["stream"] is True
            content = body["messages"][1]["content"]
            assert isinstance(content, list)
            descriptions = [json.loads(item["text"]) for item in content
                            if item["type"] == "text" and item["text"].startswith('{')]
            assert {item["source_kind"] for item in descriptions} == {"asr", "frame"}
            frames = [d for d in descriptions if d["source_kind"] == "frame"]
            speech, = [d for d in descriptions if d["source_kind"] == "asr"]
            assert (speech["start_ms"], speech["end_ms"], speech["text"]) == (100, 1900, TEXT)
            assert {0, 1000, 2000} <= {d["start_ms"] for d in frames}
            # Identical blue frames may share a JPEG. All original time IDs must remain.
            sent = {d["segment_id"] for d in frames if "same_frame_as" not in d}
            assert sent and all(d.get("same_frame_as", d["segment_id"]) in sent for d in frames)
            assert len(sent) == sum(item["type"] == "image_url" for item in content)
            calls.append(len(sent))
            frame, spoken = frames[0]["segment_id"], speech["segment_id"]
            draft = {"summary": SUMMARY, "summary_segment_ids": [spoken, frame],
                "primary_domain": "测试", "secondary_topics": ["合成画面"], "content_format": "合成素材",
                "key_claims": [], "explicitly_stated_preferences": [], "discussed_entities": [],
                "visual_observations": [{"category": "composition", "text": "合成蓝色画面", "segment_ids": [frame]}],
                "topic_evidence": [{"topic": "合成画面", "segment_ids": [frame]}],
                "cross_checks": [{"dimension": "speech_visual", "verdict": "uncertain",
                                  "text": "合成字幕与色块仅用于测试", "segment_ids": [spoken, frame]}],
                "edit_suggestions": [{"issue": "测试画面", "action": "对照色块", "verification": "回查原帧",
                                      "segment_ids": [frame]}],
                "propagation": {"thesis": "test_fixture结构", "reuse": "合成样例", "tradeoff": "仅供测试",
                    "unassessed": ["retention", "payoff", "interaction"],
                    "mechanisms": [{"stage": "hook", "moment": "蓝色画面", "audience_response": "待核实",
                                    "explanation": "合成色块", "verification": "回看", "segment_ids": [frame]}]}}
            usage = {"prompt_tokens": 10, "completion_tokens": 5}
            text = json.dumps(draft, ensure_ascii=False)
            if api_asr:
                cut = text.index("联合分析")
                parts = [{"choices": [{"delta": {"content": chunk}}]} for chunk in (text[:cut], text[cut:])]
                parts.append({"choices": [{"finish_reason": "stop"}], "usage": usage})
                events = "".join(f"data: {json.dumps(part)}\n\n" for part in parts)
                self.reply((events + "data: [DONE]\n\n").encode(), "text/event-stream")
            else:
                self.reply(json.dumps({"choices": [{"message": {"content": text}, "finish_reason": "stop"}],
                                       "usage": usage}).encode())

        def reply(self, output, content_type="application/json"):
            self.send_response(200); self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(output))); self.end_headers(); self.wfile.write(output)
    server = ThreadingHTTPServer(("127.0.0.1", 0), FixtureModel)
    thread = threading.Thread(target=server.serve_forever, daemon=True); thread.start()
    try:
        with tempfile.TemporaryDirectory(prefix="analyst-joint-offline-") as directory, patch.dict(
            os.environ, {"NO_PROXY": "127.0.0.1,localhost", "no_proxy": "127.0.0.1,localhost",
                         "HF_HUB_OFFLINE": "1", "HF_HOME": directory, "HF_HUB_CACHE": directory,
                         "ANALYST_ENABLE_LIVE": "0", "ANALYST_DOUYIN_COOKIE_FILE": "",
                         "OPENAI_API_KEY": "", "ASR_API_KEY": ""}):
            root = Path(directory); data = root / "data"; source = root / "fixture.mp4"
            subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-f", "lavfi", "-i",
                f"color=c=blue:s={size}:r=12:d={seconds}", "-f", "lavfi", "-i", f"anullsrc=r=16000:cl=mono:d={seconds}",
                "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", str(source)],
                check=True, capture_output=True, **subprocess_options())
            fingerprint = sha256_file(source)
            configuration = RuntimeSettings(model_provider="api", OPENAI_MODEL=MODEL,
                OPENAI_BASE_URL=f"http://127.0.0.1:{server.server_port}/v1", OPENAI_API_KEY=SecretStr(api_key),
                performance_mode="low_memory" if low_memory else "standard",
                **({} if api_asr else {"asr_mode": "local"}))
            model_version = configured_transcriber(configuration).model_version
            # The production route uses this namespace even in an isolated fixture DB.
            raw_version = version_key("asr", fingerprint, model_version, "pipeline-m1-v1", "real_model")
            asr_version = version_key("subs", raw_version, subtitle_track.POLICY + "+" + soundtrack.POLICY)
            factory, engine = build_session_factory(data)
            if not api_asr:
                with factory.begin() as session:
                    video = VideoRecord(platform="local", platform_video_id=fingerprint,
                        author_platform_id="local-file-no-platform-author", title="test_fixture",
                        source_url=f"local://sha256/{fingerprint}", media_path=str(source), media_sha256=fingerprint)
                    session.add(video); session.flush()
                    for version in (raw_version, asr_version):
                        session.add(TranscriptSegment(video_id=video.id, transcript_version=version,
                            segment_id=0, start_ms=100, end_ms=1900, text=TEXT, model_version=model_version[:120]))
            save_runtime_settings(data, configuration)
            port = backend.free_port(); token = secrets.token_hex(24)
            process = backend.start_process(str(data), port, token)
            headers = {"X-Analyst-Token": token}; base = f"http://127.0.0.1:{port}/api"
            try:
                backend.wait_ready(port, token)
                if api_asr:
                    config = httpx.get(base + "/settings", headers=headers, timeout=5)
                    assert config.status_code == 200 and api_key not in config.text
                    settings = config.json()
                    assert settings["asr_mode"] == "follow" and not settings["ASR_BASE_URL"] and not settings["ASR_MODEL"]
                    assert settings["OPENAI_MODEL"] == MODEL and not settings["asr_api_key_configured"]
                    probe = httpx.post(base + "/settings/asr-test", headers=headers, timeout=20)
                    assert probe.status_code == 200 and probe.json()["message"] and uploads == [16000]
                started = time.monotonic()
                response = httpx.post(base + "/local-videos", headers=headers, json={"path": str(source)}, timeout=10)
                assert response.status_code == 201, response.text
                task_id = response.json()["id"]
                for _ in range(600):
                    task = httpx.get(base + "/tasks/" + task_id, headers=headers, timeout=5).json()
                    if task["status"] in {"completed", "failed", "blocked"}: break
                    time.sleep(.1)
                assert task["status"] == "completed" and task["success_count"] == 1, task["status"]
                elapsed = round(time.monotonic() - started, 2)
                assert len(uploads) == (2 if api_asr else 0)
                snapshot = httpx.get(f"{base}/tasks/{task_id}/progress", headers=headers, timeout=5)
                assert snapshot.status_code == 200 and api_key not in snapshot.text
                events = snapshot.json()["events"]
                if low_memory:
                    assert any("低内存模式" in row["text"] for row in events)
                assert any(row["kind"] == "summary" and row["text"] == SUMMARY for row in events)
                if api_asr:
                    assert [(r["start_ms"], r["end_ms"], r["text"]) for r in events
                            if r["kind"] == "asr"] == [(100, 1900, TEXT)]
                    deltas = [r["text"] for r in events if r["kind"] == "model"]
                    assert len(deltas) >= 2 and "".join(deltas).startswith(SUMMARY)
                else:
                    assert any("复用已保存" in r["text"] for r in events if r["kind"] == "status")
                with factory() as session:
                    video_id = session.scalar(select(VideoRecord.id).where(
                        VideoRecord.platform == "local", VideoRecord.platform_video_id == fingerprint))
                    for source_version in (raw_version, asr_version):
                        row, = segments_for_version(session, video_id, source_version)
                        assert (row.start_ms, row.end_ms, row.text, row.model_version) == (100, 1900, TEXT, model_version[:120])
                    analysis = session.scalar(select(VideoAnalysis).where(VideoAnalysis.video_id == video_id))
                    assert analysis and analysis.model_id == MODEL
                    assert_analysis_integrity(session, analysis)
                    result = analysis.result
                    assert result["analysis_basis"] == "multimodal" and result["source_transcript_version"] == asr_version
                    assert result["summary"] == SUMMARY and result["sampling"]["base_max_gap_ms"] <= 1000
                    assert "grounding-v1" in result["analysis_policy"]
                    assert result["topic_evidence"][0]["topic"] == "合成画面"
                    assert result["edit_suggestions"][0]["evidence"][0]["source_kind"] == "frame"
                    assert [x["source_kind"] for x in result["cross_checks"][0]["evidence"]] == ["asr", "frame"]
                    assert result["propagation"]["assessment_basis"] == "content_hypothesis"
                    assert result["propagation"]["mechanisms"][0]["evidence"][0]["source_kind"] == "frame"
                    if api_asr:
                        assert result["audio_profile"]["music_ms"] == 0
                    version = analysis.transcript_version
                    asset_id = result["visual_observations"][0]["evidence"][0]["asset_id"]
                subtitles = httpx.get(f"{base}/videos/{video_id}/subtitles/{version}/srt", headers=headers, timeout=5)
                assert subtitles.status_code == 200
                assert subtitles.json()["content"].splitlines() == ["1", "00:00:00,100 --> 00:00:01,900", TEXT]
                expires = int(time.time()) + 300
                signature = hmac.new(token.encode(), f"{asset_id}:{expires}".encode(), hashlib.sha256).hexdigest()
                preview = httpx.get(f"http://127.0.0.1:{port}/media/{asset_id}?expires={expires}&signature={signature}")
                assert preview.status_code == 200 and preview.headers["content-type"] == "image/jpeg"
                assert preview.content.startswith(b"\xff\xd8") and len(calls) == 1
            finally:
                backend.stop_process(process, port, token); engine.dispose()
        return {"test_type": "PACKAGED_JOINT_PIPELINE_OFFLINE_FIXTURE" if backend.EXECUTABLE else "SOURCE_JOINT_PIPELINE_OFFLINE_FIXTURE",
            "provenance": "test_fixture", "real_model_tested": False, "real_asr_inference_tested": False,
            "user_settings_loaded": False, "seeded_asr_reused": not api_asr, "one_second_frames_generated": True,
            "api_asr_follow_analysis": api_asr, "synthetic_silent_wav_requests": len(uploads),
            "low_memory": low_memory, "synthetic_clip_seconds": seconds, "fixture_task_seconds": elapsed,
            "speech_probe_checked": api_asr, "asr_progress_and_model_deltas_checked": api_asr,
            "raw_and_merged_timestamps_checked": True, "grounding_and_propagation_verified": True,
            "local_http_vision_requests": len(calls), "images_received_by_fixture": calls[0],
            "joint_visual_observations_persisted": True, "original_asr_only_subtitle_export": True,
            "local_filename_not_used_as_caption": True,
            "generated_signed_frame_preview": True, "backend_terminated": process.poll() is not None}
    finally:
        server.shutdown(); server.server_close(); thread.join(timeout=5)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--api-asr", action="store_true", help="Exercise the speech probe and audio upload against a loopback fixture.")
    parser.add_argument("--low-memory", action="store_true", help="Exercise light mode with a 60 s 720p static clip.")
    parser.add_argument("--executable", type=Path); parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    backend.EXECUTABLE = args.executable.resolve(strict=True) if args.executable else None
    if args.low_memory and not args.api_asr:
        parser.error("--low-memory requires --api-asr to run the audio stage")
    result = run(api_asr=args.api_asr, low_memory=args.low_memory)
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf8")
    print(json.dumps(result))
