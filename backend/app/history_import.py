"""Offline transfer of completed history, including immutable local evidence."""

from collections import Counter
from datetime import datetime, timezone
import hashlib
from pathlib import Path
import re
import shutil
import sqlite3
import uuid

from sqlalchemy import create_engine, event, inspect, select, update
from sqlalchemy.orm import Session

from . import models
from .evidence import assert_analysis_integrity, assert_report_integrity
from .media import probe_media


ACTIVE = {"queued", "running", "pausing", "cancelling"}
TABLES = (models.TaskRecord, models.VideoRecord, models.TranscriptSegment,
          models.VisualMaterial, models.VideoAnalysis, models.AnalysisRun,
          models.TaskVideoRecord, models.CreatorReport)


def file_hash(path):
    with Path(path).open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def read_engine(path):
    uri = Path(path).resolve(strict=True).as_uri() + "?mode=ro"
    return create_engine("sqlite://", creator=lambda: sqlite3.connect(uri, uri=True))


def import_completed_history(sources, target_dir):
    """Merge [(source_directory, task_ids)] without models or credential access.

    Existing IDs must describe the same immutable records. Conflicting IDs or
    independently created IDs for the same logical record stop the import;
    references and version names are never silently rewritten.
    """
    target_dir = Path(target_dir).resolve(strict=True)
    database = target_dir / "analyst.sqlite3"
    if not database.is_file():
        raise ValueError("请先启动一次桌面软件，确认实际数据目录")
    rows = {model: {} for model in TABLES}
    profiles = {}
    for source_dir, task_ids in sources:
        source_db = Path(source_dir).resolve(strict=True) / "analyst.sqlite3"
        if source_db.resolve() == database.resolve():
            raise ValueError("来源和桌面数据目录不能相同")
        identities = set(task_ids)
        if not identities:
            raise ValueError("没有明确选择需要导入的任务")
        engine = read_engine(source_db)
        try:
            with Session(engine) as session:
                tasks = session.execute(select(models.TaskRecord.id, models.TaskRecord.status).where(models.TaskRecord.id.in_(identities))).all()
                if len(tasks) != len(identities) or any(row.status != "completed" for row in tasks):
                    raise ValueError("只能导入明确选择且已完成的任务")
                video_ids = set(session.scalars(select(models.TaskVideoRecord.video_id).where(
                    models.TaskVideoRecord.task_id.in_(identities))))
                if not video_ids:
                    raise ValueError("所选任务没有作品")
                for model in TABLES:
                    column = model.id if model == models.TaskRecord else (
                        model.task_id if model in {models.TaskVideoRecord, models.CreatorReport} else
                        model.id if model == models.VideoRecord else model.video_id)
                    values = identities if model in {models.TaskRecord, models.TaskVideoRecord, models.CreatorReport} else video_ids
                    columns = list(model.__table__.c)
                    if model == models.TaskRecord and "platform" not in {c["name"] for c in inspect(engine).get_columns("tasks")}:
                        columns = [c for c in columns if c.name != "platform"]
                    if model == models.VideoRecord and "source_metadata" not in {c["name"] for c in inspect(engine).get_columns("videos")}:
                        columns = [c for c in columns if c.name != "source_metadata"]
                    for item in session.execute(select(*columns).where(column.in_(values))).mappings():
                        record = dict(item)
                        if model == models.TaskRecord:
                            record.setdefault("platform", "local" if record["source_kind"] == "local" else "douyin")
                        if model == models.VideoRecord:
                            record.setdefault("source_metadata", {})
                        previous = rows[model].get(record["id"])
                        if previous is not None and previous != record:
                            raise ValueError("来源批次存在内容冲突的记录ID")
                        rows[model][record["id"]] = record
                if inspect(engine).has_table(models.CreatorProfile.__tablename__):
                    selected_authors = {(row["platform"], row["author_platform_id"]) for row in rows[models.VideoRecord].values()}
                    for profile in session.execute(select(models.CreatorProfile.__table__)).mappings():
                        key = (profile["platform"], profile["platform_author_id"])
                        if key in selected_authors:
                            profiles.setdefault(key, dict(profile))
        finally:
            engine.dispose()

    if any(row["status"] == "running" for row in rows[models.AnalysisRun].values()):
        raise ValueError("来源分析仍在运行，不能导入")
    if any(row["result"].get("provenance") not in {"real_model", "test_fixture"}
           for row in rows[models.VideoAnalysis].values()):
        raise ValueError("来源分析缺少有效来源标记")

    engine = create_engine(f"sqlite:///{database.as_posix()}", connect_args={"timeout": 30})
    @event.listens_for(engine, "connect")
    def foreign_keys(connection, _):
        connection.execute("PRAGMA foreign_keys=ON")

    backups = target_dir / "backups"
    backups.mkdir(exist_ok=True)
    backup = backups / ("history-import-" + datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
                        + "-" + uuid.uuid4().hex[:8] + ".sqlite3")
    created_files = []
    plans = {}
    inserted = Counter()
    try:
        with engine.connect() as connection:
            connection.exec_driver_sql("BEGIN IMMEDIATE")
            from .database import upgrade_task_platform, upgrade_video_source_metadata
            upgrade_task_platform(connection)
            upgrade_video_source_metadata(connection)
            with Session(bind=connection) as session:
                if session.scalar(select(models.TaskRecord.id).where(models.TaskRecord.status.in_(ACTIVE)).limit(1)):
                    raise ValueError("桌面仍有执行或排队任务，请先暂停任务并关闭软件")
                existing_videos = {row.id: row for row in session.scalars(select(models.VideoRecord))}
                existing_platforms = {(row.platform, row.platform_video_id): row.id for row in existing_videos.values()}
                for record in rows[models.VideoRecord].values():
                    found_id = existing_platforms.get((record["platform"], record["platform_video_id"]))
                    if found_id is not None and found_id != record["id"]:
                        raise ValueError("桌面同一作品使用了不同内部ID；已停止，未覆盖已有内容")
                    old = existing_videos.get(record["id"])
                    if old and any(getattr(old, name) != record[name] for name in (
                            "platform", "platform_video_id", "author_platform_id", "source_url", "media_sha256")):
                        raise ValueError("桌面已有作品与来源身份或媒体版本冲突")

                def plan_file(source, digest, kind):
                    if not isinstance(digest, str) or not re.fullmatch(r"[0-9a-f]{64}", digest):
                        raise ValueError("证据文件缺少有效hash")
                    source = Path(source).resolve(strict=True)
                    if not source.is_file() or file_hash(source) != digest:
                        raise ValueError("来源证据文件缺失或hash不一致")
                    if kind == "visual":
                        with source.open("rb") as stream:
                            if stream.read(2) != b"\xff\xd8":
                                raise ValueError("画面证据不是JPEG")
                    else:
                        probe_media(source)
                    destination = (target_dir / kind / "imported-history" / (digest + (".jpg" if kind == "visual" else ".mp4"))).resolve()
                    if not destination.is_relative_to(target_dir):
                        raise ValueError("导入文件目录越界")
                    if destination.exists():
                        if file_hash(destination) != digest:
                            raise ValueError("桌面证据文件hash冲突，未覆盖")
                    else:
                        plans[destination] = (source, digest)
                    return str(destination)

                for record in rows[models.VideoRecord].values():
                    if record["media_path"]:
                        old = existing_videos.get(record["id"])
                        if old and old.media_path and Path(old.media_path).is_file() and file_hash(old.media_path) == record["media_sha256"]:
                            record["media_path"] = old.media_path
                        else:
                            record["media_path"] = plan_file(record["media_path"], record["media_sha256"], "media")
                for record in rows[models.VisualMaterial].values():
                    if record["asset_path"]:
                        record["asset_path"] = plan_file(record["asset_path"], record["asset_sha256"], "visual")

                new_rows = {}
                for model in TABLES:
                    pending = []
                    for record in rows[model].values():
                        old = session.execute(select(model.__table__).where(model.id == record["id"])).mappings().first()
                        if old is not None:
                            ignored = {"processing_status", "title", "published_at", "media_path"} if model == models.VideoRecord else set()
                            if any(old[key] != value for key, value in record.items() if key not in ignored):
                                raise ValueError(f"已有{model.__tablename__}记录内容冲突，未覆盖")
                        else:
                            pending.append(record)
                    new_rows[model] = pending
                required = sum(path.stat().st_size for path, _ in plans.values()) + database.stat().st_size + 64_000_000
                if shutil.disk_usage(target_dir).free < required:
                    raise ValueError("桌面数据盘空间不足，尚未开始复制")
                # A separate reader can back up the committed database while this
                # connection reserves writes. No application rows have changed yet.
                with sqlite3.connect(database.as_uri() + "?mode=ro", uri=True) as original, sqlite3.connect(backup) as saved:
                    original.backup(saved)
                for destination, (source, digest) in plans.items():
                    destination.parent.mkdir(parents=True, exist_ok=True)
                    temporary = destination.with_name(destination.name + "." + uuid.uuid4().hex + ".part")
                    try:
                        shutil.copyfile(source, temporary)
                        if file_hash(temporary) != digest:
                            raise ValueError("复制后的证据hash不一致")
                        temporary.replace(destination)
                        created_files.append(destination)
                    finally:
                        temporary.unlink(missing_ok=True)
                for model in TABLES:
                    if new_rows[model]:
                        session.execute(model.__table__.insert(), new_rows[model])
                        inserted[model.__tablename__] = len(new_rows[model])
                if profiles:
                    models.CreatorProfile.__table__.create(connection, checkfirst=True)
                    for key, profile in profiles.items():
                        if session.get(models.CreatorProfile, key) is None:
                            session.execute(models.CreatorProfile.__table__.insert(), [profile])
                            inserted[models.CreatorProfile.__tablename__] += 1
                session.flush()
                for record in rows[models.VideoAnalysis].values():
                    assert_analysis_integrity(session, session.get(models.VideoAnalysis, record["id"]))
                for record in rows[models.CreatorReport].values():
                    assert_report_integrity(session, session.get(models.CreatorReport, record["id"]).result)
                for identity in rows[models.VideoRecord]:
                    latest = session.scalar(select(models.VideoAnalysis).where(models.VideoAnalysis.video_id == identity)
                                            .order_by(models.VideoAnalysis.created_at.desc()).limit(1))
                    if latest:
                        basis = latest.result.get("analysis_basis")
                        state = "joint_analyzed" if basis == "multimodal" else "visual_analyzed" if basis == "visual_and_caption" else "analyzed"
                        session.execute(update(models.VideoRecord).where(models.VideoRecord.id == identity).values(
                            processing_status=state, media_path=rows[models.VideoRecord][identity]["media_path"]))
                session.flush()
                connection.commit()
        return {"selected_tasks": len(rows[models.TaskRecord]), "selected_videos": len(rows[models.VideoRecord]),
            "selected_reports": len(rows[models.CreatorReport]), "inserted": dict(inserted),
            "copied_evidence_files": len(created_files), "backup_path": str(backup),
            "analysis_and_report_evidence_verified": True, "model_requests": 0}
    except BaseException:
        for path in created_files:
            if path.is_relative_to(target_dir):
                path.unlink(missing_ok=True)
        raise
    finally:
        engine.dispose()
