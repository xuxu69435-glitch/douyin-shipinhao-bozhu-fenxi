# Joint material pipeline: original images, sampled frames, captions and ASR copies.

import asyncio
import hashlib
import json
from pathlib import Path
import subprocess

from sqlalchemy import select
from .media import media_executable, subprocess_options, probe_media, download_media_candidates, download_verified_media
from .models import VideoRecord, VisualMaterial
from .insights import insight_policy
from .live_progress import emit, timed


def jpeg_asset(source, directory, timestamp=None):
    directory.mkdir(parents=True, exist_ok=True)
    temporary = directory / "frame.part.jpg"
    command = [media_executable("ffmpeg"), "-hide_banner", "-loglevel", "error", "-nostdin", "-y"]
    if timestamp is not None:
        command += ["-ss", str(timestamp / 1000)]
    command += ["-i", str(source), "-frames:v", "1", "-vf", "scale=1280:1280:force_original_aspect_ratio=decrease",
                "-pix_fmt", "yuvj420p", "-q:v", "3", str(temporary)]
    try:
        subprocess.run(command, check=True, capture_output=True, timeout=45, **subprocess_options())
        probe_media(temporary)
        digest = hashlib.sha256(temporary.read_bytes()).hexdigest()
        destination = directory / (digest + ".jpg")
        if not destination.exists():
            temporary.replace(destination)
        return destination, digest
    finally:
        temporary.unlink(missing_ok=True)


def asset_directory(scratch_dir, platform, platform_video_id):
    base = Path(scratch_dir).parent / "visual"
    return (base / platform if platform == "wxchannels" else base) / platform_video_id


async def analyze_visual(*, factory, scratch_dir, platform, platform_video_id, author_platform_id,
                         title, source_url, generator, file_path=None, image_urls=(), provenance="real_model",
                         transcript_segments=(), source_transcript_version=None, reused_transcript=False,
                         checkpoint=None, local_caption="", progress=None, fresh_id="",
                         analysis_version=None, media_hash=None, duration=None, sampled=None, audio_profile=None,
                         low_memory=False):
    from .pipeline import run_analysis, version_key, analysis_key, cached_result
    from .evidence import segments_for_version
    from .frame_sampling import sample_video, POLICY_VERSION
    if not getattr(generator, "supports_visual", False):
        raise ValueError("所选模型通道不支持图片输入，请选择 ChatGPT / Codex 或支持视觉的兼容 API 模型")
    directory = asset_directory(scratch_dir, platform, platform_video_id)
    material_version = (version_key("joint", media_hash, source_transcript_version or "no-speech",
                        title, POLICY_VERSION, provenance, *([local_caption] if local_caption else [])) if file_path else None)
    policy = insight_policy(generator, True)
    existing = []
    if material_version:
        with factory() as session:
            video_id = session.scalar(select(VideoRecord.id).where(VideoRecord.platform == platform,
                VideoRecord.platform_video_id == platform_video_id, VideoRecord.author_platform_id == author_platform_id))
            existing = segments_for_version(session, video_id, material_version)
    coverage_path = directory / f"{material_version}-coverage.json"
    coverage = {}
    if existing and coverage_path.is_file():
        emit("status", "正在核对已保存的画面")
        from .evidence import verify_material
        for item in existing:
            verify_material(item)
        coverage = json.loads(coverage_path.read_text(encoding="utf8"))
        items = None
    else:
        items = []
        caption = local_caption if platform == "local" else title
        if caption.strip():
            items.append({"source_kind": "caption", "text": caption, "start_ms": None, "end_ms": None,
                          "asset_path": None, "asset_sha256": None})
        for part in transcript_segments:
            items.append({"source_kind": getattr(part, "source_kind", "asr"), "text": part.text, "start_ms": part.start_ms,
                "end_ms": part.end_ms, "asset_path": None, "asset_sha256": None})
        if file_path:
            if progress:
                progress("sample_frames")
            if not sampled:
                emit("status", "正在提取关键帧和连续画面")
                with timed("提取画面"):
                    sampled = await sample_video(file_path, directory, duration, checkpoint,
                                                 low_memory=low_memory)
            frames, coverage = sampled
            items.extend(frames)
            coverage_path.write_text(json.dumps(coverage, ensure_ascii=False), encoding="utf8")
        else:
            for index, urls in enumerate(image_urls[:12]):
                emit("status", f"正在准备第 {index + 1}/{len(image_urls[:12])} 张图片")
                if checkpoint:
                    await checkpoint()
                raw = directory / "download.part"
                directory.mkdir(parents=True, exist_ok=True)
                async def download(url, target):
                    return await download_verified_media(url, target, max_bytes=20_000_000)
                try:
                    await download_media_candidates(urls, raw, downloader=download)
                    info = await asyncio.to_thread(probe_media, raw)
                    if any(stream.get("codec_name") not in {"mjpeg", "png", "webp", "bmp", "gif", "av1"}
                           for stream in info.get("streams", []) if stream.get("codec_type") == "video"):
                        raise ValueError("图文图片地址返回的不是受支持的图像")
                    path, digest = await asyncio.to_thread(jpeg_asset, raw, directory)
                finally:
                    raw.unlink(missing_ok=True)
                items.append({"source_kind": "image", "text": f"作品原图 {index + 1}/{len(image_urls)}（无时间戳）",
                    "start_ms": None, "end_ms": None, "asset_path": str(path), "asset_sha256": digest})
        if not any(item["asset_path"] for item in items):
            raise ValueError("没有实际图片或抽样画面，不能仅凭文字冒充联合分析")
        if not material_version:
            fingerprint = [{key: value for key, value in item.items() if key != "asset_path"} for item in items]
            material_version = version_key("visual", json.dumps(fingerprint, sort_keys=True, ensure_ascii=False), "visual-material-v1")
            analysis_version = analysis_key(material_version, generator, True, provenance, fresh_id)
    with factory.begin() as session:
        video = session.scalar(select(VideoRecord).where(VideoRecord.platform == platform,
            VideoRecord.platform_video_id == platform_video_id))
        if video is None:
            video = VideoRecord(platform=platform, platform_video_id=platform_video_id,
                author_platform_id=author_platform_id, title=title, source_url=source_url)
            session.add(video); session.flush()
        if video.author_platform_id != author_platform_id:
            raise ValueError("视觉材料作者与已保存作品冲突")
        video_id = video.id
        if not file_path:
            old = cached_result(session, video_id, analysis_version, fresh_id)
            if old:
                return old
        exists = session.scalar(select(VisualMaterial.id).where(VisualMaterial.video_id == video_id,
            VisualMaterial.transcript_version == material_version))
        if exists is None:
            for index, item in enumerate(sorted(items, key=lambda item: (item["start_ms"] if item["start_ms"] is not None else -1,
                                                                           item["source_kind"]))):
                session.add(VisualMaterial(video_id=video_id, transcript_version=material_version, segment_id=index, **item))
    with factory() as session:
        materials = segments_for_version(session, video_id, material_version)
    metadata = dict(analysis_basis="multimodal" if transcript_segments else "visual_and_caption",
            analysis_policy=policy, modalities=sorted({m.source_kind for m in materials}),
            has_effective_speech=bool(transcript_segments), source_transcript_version=source_transcript_version,
            source_asr_models=sorted({part.model_version for part in transcript_segments}),
            source_media_sha256=media_hash, sampling=coverage,
            visual_sample_count=sum(bool(item.asset_path) for item in materials),
            visual_source_kind="frame" if file_path else "image",
            visual_scope=coverage.get("scope") or f"作品图片最多12张，实际{len(image_urls[:12])}张")
    if audio_profile:
        metadata["audio_profile"] = audio_profile
    return await run_analysis(factory, generator, video_id, analysis_version, material_version,
                              materials, provenance, reused_transcript, progress, checkpoint, metadata)
