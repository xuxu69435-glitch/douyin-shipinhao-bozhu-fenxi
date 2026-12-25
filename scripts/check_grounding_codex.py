"""Explicit opt-in live model check. Fixed synthetic inputs only. No collection or user media."""
import argparse
import asyncio
import json
from pathlib import Path
import subprocess
import sys
import tempfile
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))
from app.chatgpt_plan import make_review_generator
from app.insights import anchor_insight
from app.runtime_settings import load_runtime_settings


async def run(data_dir):
    config = load_runtime_settings(data_dir, include_api_key=False)
    if config.model_provider != "codex":
        raise ValueError("Codex must be selected")
    generator = make_review_generator(config, data_dir)
    # Never remove stored login information during a diagnostic.
    generator.bridge.disconnect = lambda: None
    with tempfile.TemporaryDirectory() as temp:
        rows = []
        def add(kind, start, end, text, path=None):
            rows.append(SimpleNamespace(video_id="test_fixture", transcript_version="synthetic",
                source_kind=kind, segment_id=len(rows), start_ms=start, end_ms=end, text=text,
                asset_path=path, asset_id=str(len(rows)) if path else None))
        add("caption", None, None, "猜猜画面由红色变成了什么颜色？")
        add("asr", 0, 950, "现在是红色")
        add("asr", 1000, 1900, "现在是绿色")
        for i, color in enumerate(("red", "blue")):
            path = Path(temp) / f"{color}.jpg"
            subprocess.run(["ffmpeg", "-loglevel", "error", "-f", "lavfi", "-i",
                            f"color=c={color}:s=320x180", "-frames:v", "1", str(path)],
                           check=True, timeout=10, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            add("frame", i*1000, None, "每秒基础帧", str(path))
        try:
            draft = await generator.generate_visual(rows)
            result = anchor_insight(draft, "test_fixture", "synthetic", rows, provenance="test_fixture")
            print(json.dumps({"source": "test_fixture", "provider": "codex", "live": True,
                "topics": len(result.topic_evidence), "checks": len(result.cross_checks),
                "contrast_found": any(x["verdict"] == "contrast" for x in result.cross_checks),
                "edits": len(result.edit_suggestions), "metrics": generator.last_run}))
        except Exception as error:
            print(json.dumps({"error": type(error).__name__, "code": getattr(error, "code", None),
                              "metrics": generator.last_run}))
            raise SystemExit(1) from None


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--data-dir", type=Path, required=True)
    parser.add_argument("--live-codex", action="store_true", required=True)
    asyncio.run(run(parser.parse_args().data_dir))
