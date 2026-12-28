"""Database engine and session management supporting SQLite (local-first) and PostgreSQL."""

from __future__ import annotations

import os
from collections.abc import Generator
from pathlib import Path

from sqlalchemy import create_engine, event
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

_REPO_ROOT = Path(__file__).resolve().parents[3]
DEFAULT_DB_PATH = Path(os.environ.get("OPENSOLID_DATA_DIR", str(_REPO_ROOT / "data"))) / "opensolid.db"


def get_database_url() -> str:
    url = os.environ.get("DATABASE_URL")
    if url:
        return url
    data_dir = Path(os.environ.get("OPENSOLID_DATA_DIR", str(_REPO_ROOT / "data")))
    data_dir.mkdir(parents=True, exist_ok=True)
    return f"sqlite:///{data_dir / 'opensolid.db'}"


class Base(DeclarativeBase):
    """SQLAlchemy declarative base."""


def create_db_engine(url: str | None = None):  # type: ignore[no-untyped-def]
    target = url or get_database_url()
    connect_args: dict[str, object] = {}
    if target.startswith("sqlite"):
        connect_args["check_same_thread"] = False
    # A server database may restart under us: test a pooled connection before using it.
    eng = create_engine(target, connect_args=connect_args, future=True, pool_pre_ping=not target.startswith("sqlite"))

    if target.startswith("sqlite"):
        @event.listens_for(eng, "connect")
        def _set_sqlite_pragmas(dbapi_connection, _connection_record):  # type: ignore[no-untyped-def]
            cur = dbapi_connection.cursor()
            cur.execute("PRAGMA journal_mode=WAL;")
            cur.execute("PRAGMA foreign_keys=ON;")
            cur.execute("PRAGMA busy_timeout=5000;")
            cur.close()

    return eng


engine = create_db_engine()
SessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False, expire_on_commit=False)


def configure_database(url: str) -> None:
    """Reconfigure global engine & SessionLocal (used by tests and CLI)."""
    global engine, SessionLocal
    engine.dispose()
    engine = create_db_engine(url)
    SessionLocal = sessionmaker(
        bind=engine, autoflush=False, autocommit=False, expire_on_commit=False
    )


def get_db() -> Generator[Session, None, None]:
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()
