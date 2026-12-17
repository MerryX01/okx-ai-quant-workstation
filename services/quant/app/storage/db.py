from __future__ import annotations

import logging
import shutil
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

from sqlalchemy import create_engine, event, text
from sqlalchemy.orm import Session, sessionmaker

from .models import Base

log = logging.getLogger(__name__)


def _utc_stamp() -> str:
    return datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")


class Database:
    def __init__(self, data_dir: Path):
        self.data_dir = Path(data_dir)
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.path = self.data_dir / "quant.db"
        self.engine = create_engine(
            f"sqlite:///{self.path.as_posix()}",
            connect_args={"check_same_thread": False, "timeout": 15},
            future=True,
        )

        @event.listens_for(self.engine, "connect")
        def _set_pragma(dbapi_conn, _record):  # pragma: no cover - driver hook
            cur = dbapi_conn.cursor()
            cur.execute("PRAGMA journal_mode=WAL")
            cur.execute("PRAGMA foreign_keys=ON")
            cur.execute("PRAGMA busy_timeout=15000")
            cur.execute("PRAGMA synchronous=NORMAL")
            cur.close()

        self.SessionLocal = sessionmaker(bind=self.engine, expire_on_commit=False, future=True)
        self._migrate()

    def session(self) -> Session:
        return self.SessionLocal()

    # ---- migrations -------------------------------------------------------
    def _migrate(self) -> None:
        with self.engine.begin() as conn:
            conn.execute(text("CREATE TABLE IF NOT EXISTS schema_migrations (version INTEGER PRIMARY KEY, name TEXT, applied_at TEXT)"))
            current = conn.execute(text("SELECT COALESCE(MAX(version), 0) FROM schema_migrations")).scalar() or 0
            pending = [m for m in MIGRATIONS if m[0] > current]
            if pending and self.path.exists() and current > 0:
                self.backup(f"pre_migration_v{current}")
            for version, name, fn in pending:
                log.info("applying migration %s %s", version, name)
                fn(conn)
                conn.execute(
                    text("INSERT INTO schema_migrations(version, name, applied_at) VALUES (:v, :n, :t)"),
                    {"v": version, "n": name, "t": datetime.now(timezone.utc).isoformat()},
                )

    # ---- backup / restore -------------------------------------------------
    @property
    def backup_dir(self) -> Path:
        d = self.data_dir / "backups"
        d.mkdir(parents=True, exist_ok=True)
        return d

    def backup(self, label: str = "manual") -> Path:
        """Consistent SQLite online backup using the backup API (WAL safe)."""
        dest = self.backup_dir / f"quant_{label}_{_utc_stamp()}.db"
        src = sqlite3.connect(str(self.path))
        try:
            dst = sqlite3.connect(str(dest))
            try:
                src.backup(dst)
            finally:
                dst.close()
        finally:
            src.close()
        return dest

    def list_backups(self) -> list[dict]:
        items = []
        for p in sorted(self.backup_dir.glob("quant_*.db"), key=lambda x: x.stat().st_mtime, reverse=True):
            items.append({"name": p.name, "path": str(p), "size": p.stat().st_size, "created_at": datetime.fromtimestamp(p.stat().st_mtime, timezone.utc).isoformat()})
        return items

    def restore(self, backup_name: str) -> None:
        src = self.backup_dir / Path(backup_name).name
        if not src.exists():
            raise FileNotFoundError(backup_name)
        self.engine.dispose()
        # safety copy of current state before overwrite
        if self.path.exists():
            shutil.copy2(self.path, self.data_dir / f"quant_pre_restore_{_utc_stamp()}.db")
        for suffix in ("-wal", "-shm"):
            side = Path(str(self.path) + suffix)
            if side.exists():
                side.unlink()
        shutil.copy2(src, self.path)

    def close(self) -> None:
        self.engine.dispose()


def _m1(conn) -> None:
    Base.metadata.create_all(conn)


MIGRATIONS: list[tuple[int, str, object]] = [
    (1, "initial schema", _m1),
]