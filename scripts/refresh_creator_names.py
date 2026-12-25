"""Fetch missing creator nicknames from existing public works, without analysis."""

import argparse
import asyncio
from datetime import datetime, timezone
import json
from pathlib import Path
import sqlite3
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))
from sqlalchemy import select
from app.browser_collector import BrowserCollector
from app.database import build_session_factory
from app.douyin_session import cookie_metadata, load_cookie
from app.job_processor import safe_error
from app.models import CreatorProfile, TaskRecord, TaskVideoRecord, VideoRecord


async def refresh(data_dir):
    database = data_dir / "analyst.sqlite3"
    if not database.is_file():
        raise ValueError("请选择已初始化的应用数据目录")
    cookie = load_cookie(data_dir)
    if not cookie or not cookie_metadata(cookie)["login_marker_present"]:
        raise ValueError("请先在软件中完成抖音登录并保存状态")
    backups = data_dir / "backups"
    backups.mkdir(exist_ok=True)
    backup = backups / ("creator-names-" + datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ") + ".sqlite3")
    with sqlite3.connect(database.as_uri() + "?mode=ro", uri=True) as original, sqlite3.connect(backup) as saved:
        original.backup(saved)
    factory, engine = build_session_factory(data_dir)
    try:
        with factory() as session:
            candidates = {}
            for author_id, url in session.execute(select(VideoRecord.author_platform_id, VideoRecord.source_url)
                    .join(TaskVideoRecord, TaskVideoRecord.video_id == VideoRecord.id)
                    .join(TaskRecord, TaskVideoRecord.task_id == TaskRecord.id)
                    .where(TaskRecord.source_kind == "profile", VideoRecord.platform == "douyin",
                           TaskRecord.platform_id == VideoRecord.author_platform_id)):
                if session.get(CreatorProfile, ("douyin", author_id)) is None:
                    urls = candidates.setdefault(author_id, [])
                    if url not in urls and len(urls) < 2:
                        urls.append(url)
        collector = BrowserCollector(cookie=cookie, background=True, timeout=60)
        outcomes = []
        for author_id, urls in candidates.items():
            try:
                for index, url in enumerate(urls):
                    try:
                        candidate = await collector.video_detail(url)
                        break
                    except Exception as exc:
                        if getattr(exc, "code", None) != "DOUYIN_CONTENT_UNAVAILABLE":
                            raise
                        if index == len(urls) - 1:
                            works = await collector.author_works(author_id, 10)
                            candidate = next((item for item in works.videos if item.author_name), None)
                            if candidate is None:
                                raise ValueError("正常主页未提供可核实的作者昵称") from None
                if candidate.author_platform_id != author_id or not candidate.author_name:
                    raise ValueError("返回的作者身份不匹配或缺少昵称")
                with factory.begin() as session:
                    existing = session.get(CreatorProfile, ("douyin", author_id))
                    if existing is None:
                        session.add(CreatorProfile(platform="douyin", platform_author_id=author_id,
                                                   display_name=candidate.author_name))
                result = {"author_id": author_id, "display_name": candidate.author_name, "status": "saved"}
            except Exception as exc:
                result = {"author_id": author_id, "status": "failed", "reason": safe_error(exc)}
            outcomes.append(result)
            print(json.dumps(result, ensure_ascii=False), flush=True)
        return {"test_type": "REAL_CREATOR_METADATA_ONLY", "creators": outcomes,
                "saved": sum(row["status"] == "saved" for row in outcomes),
                "failed": sum(row["status"] == "failed" for row in outcomes), "model_requests": 0}
    finally:
        engine.dispose()


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf8")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-dir", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    result = asyncio.run(refresh(args.data_dir.resolve(strict=True)))
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf8")
    raise SystemExit(1 if result["failed"] else 0)
