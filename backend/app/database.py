"""SQLite persistence owned by the local sidecar."""

from pathlib import Path

from sqlalchemy import create_engine, event
from sqlalchemy.orm import DeclarativeBase, sessionmaker


class Base(DeclarativeBase):
    pass


def upgrade_task_platform(connection):
    columns = {row[1] for row in connection.exec_driver_sql("PRAGMA table_info(tasks)")}
    if columns and "platform" not in columns:
        connection.exec_driver_sql("ALTER TABLE tasks ADD COLUMN platform VARCHAR(24) NOT NULL DEFAULT 'douyin'")
        connection.exec_driver_sql("UPDATE tasks SET platform='local' WHERE source_kind='local'")


def upgrade_video_source_metadata(connection):
    columns = {row[1] for row in connection.exec_driver_sql("PRAGMA table_info(videos)")}
    if columns and "source_metadata" not in columns:
        connection.exec_driver_sql("ALTER TABLE videos ADD COLUMN source_metadata JSON NOT NULL DEFAULT '{}'")


def build_session_factory(data_dir: Path):
    data_dir.mkdir(parents=True, exist_ok=True)
    db_path = data_dir / "analyst.sqlite3"
    engine = create_engine(f"sqlite:///{db_path.as_posix()}", connect_args={"check_same_thread": False}, pool_pre_ping=True)

    @event.listens_for(engine, "connect")
    def set_sqlite_pragma(dbapi_connection, _record):
        cursor = dbapi_connection.cursor()
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.execute("PRAGMA journal_mode=WAL")
        cursor.close()

    Base.metadata.create_all(engine)
    # Existing 0.1.12 databases have no task platform. Preserve every old row
    # and version; migration is transactional and can be retried after restart.
    with engine.begin() as connection:
        upgrade_task_platform(connection)
        upgrade_video_source_metadata(connection)
        for table, field, spec in (("tasks", "force_reanalyze", "BOOLEAN NOT NULL DEFAULT 0"),
                                   ("task_videos", "result_version", "VARCHAR(80)")):
            if field not in {r[1] for r in connection.exec_driver_sql(f"PRAGMA table_info({table})")}:
                connection.exec_driver_sql(f"ALTER TABLE {table} ADD COLUMN {field} {spec}")
    return sessionmaker(bind=engine, autoflush=False, expire_on_commit=False), engine
