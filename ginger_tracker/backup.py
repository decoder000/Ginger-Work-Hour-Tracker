"""Backup snapshots and corruption recovery."""

from __future__ import annotations

import os
import shutil
import sqlite3
import time
from datetime import datetime
from pathlib import Path

from .fsutil import fsync_file

BACKUP_PREFIX = "ginger_tracker_"
BACKUP_SUFFIX = ".db"


def list_backups(backups_dir: Path) -> list[Path]:
    """Backups sorted oldest -> newest (file names embed a sortable stamp)."""
    return sorted(p for p in Path(backups_dir).glob(f"{BACKUP_PREFIX}*{BACKUP_SUFFIX}") if p.is_file())


def create_backup(conn: sqlite3.Connection, backups_dir: Path, keep: int = 30,
                  reason: str = "auto") -> Path:
    """Consistent online snapshot via the SQLite backup API, written to a
    temp file, fsync'd, then atomically renamed into place."""
    backups_dir = Path(backups_dir)
    backups_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S_%f")
    safe_reason = "".join(ch for ch in reason if ch.isalnum() or ch in "-_")[:20] or "auto"
    final = backups_dir / f"{BACKUP_PREFIX}{stamp}_{safe_reason}{BACKUP_SUFFIX}"
    tmp = final.with_suffix(".tmp")
    dst = sqlite3.connect(str(tmp))
    try:
        conn.backup(dst)
    finally:
        dst.close()
    fsync_file(tmp)
    os.replace(tmp, final)
    rotate_backups(backups_dir, keep)
    return final


def rotate_backups(backups_dir: Path, keep: int) -> None:
    backups = list_backups(backups_dir)
    for old in backups[: max(0, len(backups) - max(1, keep))]:
        try:
            old.unlink()
        except OSError:
            pass


def _backup_is_valid(path: Path) -> bool:
    try:
        c = sqlite3.connect(f"file:{path.as_posix()}?mode=ro", uri=True)
        try:
            return c.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        finally:
            c.close()
    except sqlite3.Error:
        return False


def restore_latest_backup(db_path: Path, backups_dir: Path) -> Path | None:
    """Quarantine a corrupt database and restore the newest valid backup.
    Returns the backup used, or None when no valid backup exists (a fresh
    database will then be created)."""
    db_path = Path(db_path)
    stamp = time.strftime("%Y%m%d_%H%M%S")
    for suffix in ("", "-wal", "-shm"):
        p = Path(str(db_path) + suffix)
        if p.exists():
            os.replace(p, Path(f"{p}.corrupt_{stamp}"))
    for candidate in reversed(list_backups(backups_dir)):
        if _backup_is_valid(candidate):
            tmp = db_path.with_suffix(".restore.tmp")
            shutil.copyfile(candidate, tmp)
            fsync_file(tmp)
            os.replace(tmp, db_path)
            return candidate
    return None
