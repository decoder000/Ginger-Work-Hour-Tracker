"""Startup helpers: logging, opening (and if needed repairing) the database."""

from __future__ import annotations

import logging
import sqlite3
from logging.handlers import RotatingFileHandler

from .backup import restore_latest_backup
from .paths import AppPaths
from .storage import Storage

log = logging.getLogger(__name__)


def setup_logging(paths: AppPaths, verbose: bool = False) -> None:
    root = logging.getLogger()
    if any(isinstance(h, RotatingFileHandler) for h in root.handlers):
        return
    root.setLevel(logging.DEBUG if verbose else logging.INFO)
    fh = RotatingFileHandler(paths.logs / "ginger_tracker.log", maxBytes=1_000_000,
                             backupCount=5, encoding="utf-8")
    fh.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
    root.addHandler(fh)


def open_storage(paths: AppPaths) -> Storage:
    """Open the database; if it is corrupt, quarantine it and restore the
    newest valid backup snapshot."""
    try:
        storage = Storage(paths.db_file)
        if storage.integrity_ok():
            return storage
        storage.conn.close()
        log.error("integrity check failed for %s", paths.db_file)
    except sqlite3.DatabaseError:
        log.exception("could not open %s", paths.db_file)
    used = restore_latest_backup(paths.db_file, paths.backups)
    log.warning("restored database from %s", used if used else "(no backup - fresh database)")
    return Storage(paths.db_file)
