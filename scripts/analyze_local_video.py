"""Opt-in, REAL local-media ASR + LLM smoke path. Never runs on test fixtures."""

import argparse
import asyncio
import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from app.database import build_session_factory
from app.live_progress import TaskProgress
from app.chatgpt_plan import make_generator
from app import models
from app.pipeline import analyze_local_file
from app.resources import configured_transcriber
from app.runtime_settings import load_runtime_settings


async def stream_cli(analysis):
    """Opt-in progress on stderr, keeping stdout machine-readable."""
    updates = TaskProgress()
    async def run():
        with updates.run("local"):
            return await analysis
    job = asyncio.create_task(run())
    await asyncio.sleep(0)
    cursor = 0
    while True:
        batch = await updates.read("local", cursor, 1000)
        cursor = batch["cursor"]
        for event in batch["events"]:
            print(json.dumps(event, ensure_ascii=False), file=sys.stderr, flush=True)
        if job.done():
            return await job


def main():
    parser = argparse.ArgumentParser(description="True local ASR + LLM with persisted evidence")
    parser.add_argument("path", type=Path, help="local MP4/MOV/MKV with permission to analyze")
    parser.add_argument("--data-dir", type=Path,
                        default=Path(os.getenv("LOCALAPPDATA") or Path.home() / ".local" / "share") / "com.douyinanalyst.desktop")
    parser.add_argument("--whisper-model", help="Use local Whisper for this run instead of the speech API")
    parser.add_argument("--progress", action="store_true",
                        help="Print subtitle and model preview events as JSON lines to stderr")
    parser.add_argument("--report", action="store_true", help="Include the completed report in stdout JSON")
    args = parser.parse_args()
    configuration = load_runtime_settings(args.data_dir, include_asr_key=not args.whisper_model)
    if args.whisper_model:
        configuration.asr_mode = "local"
        configuration.whisper_model = args.whisper_model
    generator = make_generator(configuration, args.data_dir)
    factory, engine = build_session_factory(args.data_dir)
    try:
        analysis = analyze_local_file(
            args.path, factory, args.data_dir / "tmp",
            configured_transcriber(configuration), generator,
        )
        result = asyncio.run(stream_cli(analysis) if args.progress else analysis)
        output = vars(result).copy()
        if args.report and result.analysis_version:
            from app.evidence import assert_analysis_integrity
            with factory() as session:
                row = session.query(models.VideoAnalysis).filter_by(
                    video_id=result.video_id, analysis_version=result.analysis_version).one()
                assert_analysis_integrity(session, row)
                output["report"] = row.result
        print(json.dumps(output, ensure_ascii=False, indent=2))
    finally:
        engine.dispose()


if __name__ == "__main__":
    main()
