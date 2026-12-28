"""FFmpeg frame indexing: 1 Hz coverage plus bounded scene/motion context."""

import asyncio
from bisect import bisect_left
import hashlib
import math
from pathlib import Path
import re
import subprocess
import tempfile
import time

from .media import media_executable, subprocess_options

POLICY_VERSION = "one-hz-scene-motion-v1"
MAX_DURATION_SECONDS = 1800
MAX_SELECTED_FRAMES = 2000
MAX_DENSE_WINDOWS = 12
MAX_SCENES = 48


def read_frame_index(path):
    frames = []
    for line in Path(path).read_text(encoding="utf8").splitlines():
        match = re.match(r"frame:(\d+)\s+pts:\s*\S+\s+pts_time:([\d.e+-]+)", line)
        if match:
            frames.append({"file_index": int(match[1]) + 1, "start_ms": round(float(match[2]) * 1000),
                           "mafd": 0.0, "score": 0.0})
        elif frames and line.startswith("lavfi.scd.") and "=" in line:
            key, value = line.split("=", 1)
            if key in {"lavfi.scd.mafd", "lavfi.scd.score"}:
                frames[-1][key.rsplit(".", 1)[1]] = float(value)
    if not frames or frames[0]["start_ms"] != 0 or any(
            b["start_ms"] <= a["start_ms"] for a, b in zip(frames, frames[1:])):
        raise ValueError("FFmpeg画面索引为空或时间顺序无效")
    return frames


def select_frames(frames, duration):
    times = [row["start_ms"] for row in frames]
    selected = {}
    for second in range(math.ceil(duration)):
        index = min(bisect_left(times, second * 1000), len(frames) - 1)
        selected.setdefault(index, set()).add("每秒基础帧")
    selected.setdefault(len(frames) - 1, set()).add("末尾覆盖")
    base_times = sorted(times[index] for index in selected)
    all_scenes = [i for i, row in enumerate(frames) if row["score"] >= 10]
    scene_indices = sorted(sorted(all_scenes, key=lambda i: frames[i]["score"], reverse=True)[:MAX_SCENES])
    for index in scene_indices:
        for neighbor in (max(0, index - 1), index):
            selected.setdefault(neighbor, set()).add("镜头变化候选前后帧")
    # MAFD is only a visual-change heuristic, not evidence of camera movement.
    # Prefer within-scene change, then inspect short consecutive sequences.
    candidates = sorted(range(1, len(frames)), key=lambda i: frames[i]["mafd"], reverse=True)
    windows = []
    for index in candidates:
        center = times[index]
        if frames[index]["mafd"] < 0.5 or center < 1000 or center + 1000 > times[-1]:
            continue
        if any(abs(center - times[scene]) <= 1500 for scene in all_scenes):
            continue
        if any(abs(center - other) < 10_000 for other in windows):
            continue
        windows.append(center)
        for neighbor, timestamp in enumerate(times):
            if center - 1000 <= timestamp <= center + 1000:
                selected.setdefault(neighbor, set()).add(f"连续帧窗口{len(windows)}")
        if len(windows) >= MAX_DENSE_WINDOWS:
            break
    if len(selected) > MAX_SELECTED_FRAMES:
        raise ValueError("每秒画面与连续帧超过2000张上限；请拆分视频，未静默降低密度")
    rows = [{**frames[index], "labels": sorted(labels)} for index, labels in sorted(selected.items())]
    return rows, {"policy_version": POLICY_VERSION, "base_fps": 1, "index_max_fps": 4,
        "duration_seconds": duration, "base_frames": len(base_times), "selected_frames": len(rows),
        "base_max_gap_ms": max((b - a for a, b in zip(base_times, base_times[1:])), default=0),
        "scene_candidates": len(all_scenes), "scene_candidates_selected": len(scene_indices),
        "dense_windows": len(windows), "dense_window_centers_ms": windows,
        "scope": "全时长每秒基础帧；镜头变化候选最多48处；局部连续帧窗口最多12处、每处2秒、最高4帧/秒。"
                 "画面变化分数不等于运镜；未覆盖的帧间动作与声音不作断言。"}


async def sample_video(source, directory, duration, checkpoint=None, *, low_memory=False):
    if not 0 < duration <= MAX_DURATION_SECONDS:
        raise ValueError("每秒画面分析支持最长30分钟；超出时请拆分视频，未截断或降采样")
    directory = Path(directory).resolve()
    directory.mkdir(parents=True, exist_ok=True)
    # TemporaryDirectory removes only its own generated directory under this root.
    with tempfile.TemporaryDirectory(prefix="frame-index-", dir=directory) as name:
        temporary = Path(name).resolve()
        if temporary.parent != directory:
            raise ValueError("画面临时目录越界")
        command = [media_executable("ffmpeg"), "-hide_banner", "-loglevel", "error", "-nostdin", "-y",
            "-threads", "1" if low_memory else "2", "-filter_threads", "1" if low_memory else "2",
            "-i", str(Path(source).resolve()), "-map", "0:v:0", "-an", "-sn", "-dn", "-vf",
            "setpts=PTS-STARTPTS,select='isnan(prev_selected_t)+gte(t-prev_selected_t,0.249)',"
            "scale=960:960:force_original_aspect_ratio=decrease,scdet=threshold=10,"
            "metadata=mode=print:file=index.txt", "-fps_mode", "vfr", "-pix_fmt", "yuvj420p",
            "-threads", "1" if low_memory else "2", "-q:v", "5", "frame-%06d.jpg"]
        with (temporary / "ffmpeg-error.txt").open("wb") as error_file:
            process = subprocess.Popen(command, cwd=temporary, stdout=subprocess.DEVNULL,
                                       stderr=error_file, **subprocess_options())
            deadline = time.monotonic() + max(120, duration * 2)
            try:
                while process.poll() is None:
                    if checkpoint:
                        await checkpoint()
                    if time.monotonic() > deadline:
                        raise TimeoutError("画面索引超时，已停止本次FFmpeg")
                    await asyncio.sleep(0.25)
                if process.returncode:
                    raise ValueError("FFmpeg画面索引失败，未生成分析")
            finally:
                if process.poll() is None:
                    process.kill()
                await asyncio.to_thread(process.wait)
        indexed = read_frame_index(temporary / "index.txt")
        files = list(temporary.glob("frame-*.jpg"))
        if len(files) != len(indexed):
            raise ValueError("画面文件数量与真实时间索引不一致")
        selected, coverage = select_frames(indexed, duration)
        materials = []
        for index, row in enumerate(selected):
            if checkpoint and index % 16 == 0:
                await checkpoint()
            path = temporary / f"frame-{row['file_index']:06d}.jpg"
            digest = hashlib.sha256(path.read_bytes()).hexdigest()
            destination = directory / (digest + ".jpg")
            if not destination.exists():
                path.replace(destination)
            materials.append({"source_kind": "frame", "text": "、".join(row["labels"]),
                "start_ms": row["start_ms"], "end_ms": None,
                "asset_path": str(destination), "asset_sha256": digest})
        return materials, coverage
