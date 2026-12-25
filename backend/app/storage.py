"""Quiescent, verified data-directory copies. The desktop activates the result."""

import asyncio
from contextlib import closing
import hashlib
import json
from pathlib import Path
import shutil
import sqlite3
import uuid

from fastapi import HTTPException
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

from .evidence import assert_analysis_integrity, assert_report_integrity
from .models import CreatorReport, VideoAnalysis

DATA_FOLDER = "Douyin Analyst Data"
POINTER_FILE = "storage-location.json"
EXCLUDED = {"EBWebView", "analyst.sqlite3", "analyst.sqlite3-wal", "analyst.sqlite3-shm", POINTER_FILE}
ACTIVE = {"queued", "running", "pausing", "cancelling"}


def digest(path):
    with Path(path).open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def copy_data_directory(source, destination):
    """Copy into an app-owned new directory; leave the source and pointer intact."""
    source = Path(source).resolve(strict=True)
    destination = Path(destination)
    if not destination.is_absolute() or destination.name != DATA_FOLDER:
        raise ValueError("请选择保存文件夹，软件将在其中创建独立数据目录")
    parent = destination.parent.resolve(strict=True)
    destination = parent / DATA_FOLDER
    if destination.exists():
        raise ValueError("目标已有数据目录，请选择其他文件夹，避免覆盖已有内容")
    if parent.is_relative_to(source) or source.is_relative_to(destination):
        raise ValueError("新旧数据目录不能相同或互相包含")
    database = source / "analyst.sqlite3"
    with closing(sqlite3.connect(database.as_uri() + "?mode=ro", uri=True)) as original:
        if original.execute("select id from tasks where status in ('queued','running','pausing','cancelling') limit 1").fetchone():
            raise ValueError("请先暂停或完成排队和运行中的任务，再迁移数据")
        if original.execute("select id from analysis_runs where status='running' limit 1").fetchone():
            raise ValueError("分析仍在执行，请完成或暂停后重试")

    files = []
    def inventory(folder):
        for path in folder.iterdir():
            if folder == source and path.name in EXCLUDED:
                continue
            if path.is_symlink() or path.is_junction():
                raise ValueError("数据目录中含有链接或挂载目录，未执行迁移")
            if path.is_dir():
                inventory(path)
            elif path.is_file():
                files.append(path)
    inventory(source)
    required = sum(path.stat().st_size for path in files) + database.stat().st_size + 128_000_000
    wal = source / "analyst.sqlite3-wal"
    if wal.is_file():
        required += wal.stat().st_size
    if shutil.disk_usage(parent).free < required:
        raise ValueError("目标磁盘空间不足，尚未开始复制")
    stage = parent / (".douyin-migration-" + uuid.uuid4().hex)
    stage.mkdir()
    promoted = False
    try:
        for path in files:
            copied = stage / path.relative_to(source)
            copied.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(path, copied)
            if digest(copied) != digest(path):
                raise ValueError("复制文件校验失败，原数据保持不变")
        with closing(sqlite3.connect(database.as_uri() + "?mode=ro", uri=True)) as original, closing(sqlite3.connect(stage / "analyst.sqlite3")) as copied:
            original.backup(copied)

        def relocated(value, *, required_file=False):
            path = Path(value).resolve()
            if not path.is_relative_to(source):
                if required_file:
                    raise ValueError("有证据文件位于当前数据目录之外，请先导入本机数据再迁移")
                return value
            relative = path.relative_to(source)
            if required_file and not (stage / relative).is_file():
                raise ValueError("原媒体或画面缺失，未切换保存位置")
            return str(destination / relative)

        with closing(sqlite3.connect(stage / "analyst.sqlite3")) as copied, copied:
            for table, field, hash_field in (("videos", "media_path", "media_sha256"), ("visual_materials", "asset_path", "asset_sha256")):
                for identity, path, expected_hash in copied.execute(f"select id,{field},{hash_field} from {table} where {field} is not null").fetchall():
                    new_path = relocated(path, required_file=True)
                    if expected_hash and digest(stage / Path(path).resolve().relative_to(source)) != expected_hash:
                        raise ValueError("原媒体或画面的hash不一致，未切换保存位置")
                    copied.execute(f"update {table} set {field}=? where id=?", (new_path, identity))
            for identity, path in copied.execute("select id,input_text from tasks where source_kind='local'").fetchall():
                copied.execute("update tasks set input_text=? where id=?", (relocated(path, required_file=True), identity))
            if copied.execute("PRAGMA integrity_check").fetchone()[0] != "ok" or copied.execute("PRAGMA foreign_key_check").fetchall():
                raise ValueError("数据库完整性校验失败，未切换保存位置")
        settings = stage / "model-settings.json"
        if settings.is_file():
            values = json.loads(settings.read_text(encoding="utf8"))
            changed = False
            for key in ("whisper_model", "cookie_file"):
                if values.get(key) and Path(values[key]).is_absolute():
                    new_value = relocated(values[key])
                    if new_value != values[key]:
                        values[key] = new_value
                        changed = True
            if changed:
                settings.write_text(json.dumps(values, ensure_ascii=False, indent=2), encoding="utf8")
        manifest = {"source": str(source), "destination": str(destination), "copied_files": len(files),
                    "copied_bytes": sum(path.stat().st_size for path in files), "model_requests": 0}
        (stage / ".storage-migration.json").write_text(json.dumps(manifest, ensure_ascii=False), encoding="utf8")
        # Renaming the whole new directory avoids a partially published database.
        stage.rename(destination)
        promoted = True
        engine = create_engine(f"sqlite:///{(destination / 'analyst.sqlite3').as_posix()}")
        try:
            with Session(engine) as session:
                for analysis in session.scalars(select(VideoAnalysis)):
                    assert_analysis_integrity(session, analysis)
                for report in session.scalars(select(CreatorReport)):
                    assert_report_integrity(session, report.result)
        finally:
            engine.dispose()
        return {**manifest, "source_preserved": True, "evidence_verified": True}
    except BaseException:
        cleanup = destination if promoted else stage
        # Only our newly created child of the explicitly selected parent is removed.
        if cleanup.resolve().parent == parent and cleanup.name in {DATA_FOLDER, stage.name}:
            shutil.rmtree(cleanup)
        raise


class StorageGate:
    def __init__(self):
        self.condition = asyncio.Condition()
        self.active = 0
        self.frozen = False
        self.copying = False

    async def middleware(self, request, call_next):
        path = request.url.path
        if not path.startswith("/api/") or path in {"/api/health", "/api/shutdown", "/api/storage/migrate", "/api/storage/abort"}:
            return await call_next(request)
        async with self.condition:
            if self.frozen:
                return JSONResponse(status_code=409, content={"detail": "数据位置正在切换，请等待重启"})
            self.active += 1
        try:
            return await call_next(request)
        finally:
            async with self.condition:
                self.active -= 1
                self.condition.notify_all()

    async def begin(self):
        async with self.condition:
            if self.frozen:
                raise HTTPException(409, "已有目录迁移正在进行")
            self.frozen = self.copying = True
            try:
                await asyncio.wait_for(self.condition.wait_for(lambda: self.active == 0), 35)
            except TimeoutError:
                self.frozen = self.copying = False
                raise HTTPException(409, "仍有请求正在处理，请稍后重试") from None
            except BaseException:
                self.frozen = self.copying = False
                raise


class MigrationDestination(BaseModel):
    destination: str = Field(min_length=1, max_length=3000)


def register_storage_routes(app, api, data_dir, login_active):
    gate = StorageGate()
    app.middleware("http")(gate.middleware)

    @api.post("/storage/migrate")
    async def migrate(body: MigrationDestination):
        await gate.begin()
        try:
            if login_active():
                raise ValueError("请先完成或取消当前登录，再迁移数据")
            task = asyncio.create_task(asyncio.to_thread(copy_data_directory, data_dir, Path(body.destination)))
            try:
                result = await asyncio.shield(task)
            except asyncio.CancelledError:
                await task
                raise
            gate.copying = False
            # Keep old-side writes frozen until the host saves the pointer and restarts.
            return result
        except (ValueError, OSError, TimeoutError) as exc:
            gate.frozen = gate.copying = False
            raise HTTPException(409, str(exc)) from None
        except BaseException:
            gate.frozen = gate.copying = False
            raise

    @api.post("/storage/abort")
    async def abort():
        if gate.copying:
            raise HTTPException(409, "数据仍在复制，请等待完成")
        gate.frozen = False
        return {"source_preserved": True}

    return gate
