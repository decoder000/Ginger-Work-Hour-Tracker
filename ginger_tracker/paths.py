"""Resolution of the persistent per-user data directory and bundled assets.

All mutable runtime files (SQLite database, backups, exports, logs) ALWAYS
live in the user's local AppData folder — never inside ``Program Files`` or
the frozen executable's installation directory::

    %LOCALAPPDATA%\\GingerTracker\\
        ginger_tracker.db
        backups\\
        exports\\
        logs\\
"""

from __future__ import annotations

import ctypes
import os
import sys
from dataclasses import dataclass
from pathlib import Path

from . import APP_NAME

ENV_OVERRIDE = "GINGER_TRACKER_HOME"
DB_FILENAME = "ginger_tracker.db"
CSIDL_LOCAL_APPDATA = 0x001C


def _win32_local_appdata() -> Path | None:
    """Fallback query via Shell32 if %LOCALAPPDATA% is missing from environ."""
    if sys.platform != "win32":
        return None
    try:
        buf = ctypes.create_unicode_buffer(260)
        hr = ctypes.windll.shell32.SHGetFolderPathW(None, CSIDL_LOCAL_APPDATA, None, 0, buf)
        if hr == 0 and buf.value:
            return Path(buf.value)
    except Exception:
        pass
    candidate = Path.home() / "AppData" / "Local"
    return candidate if candidate.exists() else None


def default_base_dir() -> Path:
    """Return ``%LOCALAPPDATA%\\GingerTracker`` on Windows (or env override)."""
    override = os.environ.get(ENV_OVERRIDE, "").strip()
    if override:
        return Path(override).expanduser().resolve()
    local = os.environ.get("LOCALAPPDATA", "").strip()
    if local:
        return Path(local) / APP_NAME
    win_local = _win32_local_appdata()
    if win_local is not None:
        return win_local / APP_NAME
    if sys.platform == "win32":
        return Path.home() / "AppData" / "Local" / APP_NAME
    return Path.home() / ".local" / "share" / APP_NAME


def resource_path(relative: str | Path) -> Path:
    """Locate a read-only bundled asset (e.g. ``assets/ginger_tracker.ico``)
    both when running from source and when frozen by PyInstaller."""
    rel = Path(relative)
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        candidate = Path(meipass) / rel
        if candidate.exists():
            return candidate
    if getattr(sys, "frozen", False):
        exe_dir = Path(sys.executable).resolve().parent
        for base in (exe_dir, exe_dir / "_internal"):
            candidate = base / rel
            if candidate.exists():
                return candidate
    return Path(__file__).resolve().parent.parent / rel


@dataclass(frozen=True)
class AppPaths:
    base: Path

    @property
    def db_file(self) -> Path:
        return self.base / DB_FILENAME

    @property
    def backups(self) -> Path:
        return self.base / "backups"

    @property
    def exports(self) -> Path:
        return self.base / "exports"

    @property
    def logs(self) -> Path:
        return self.base / "logs"

    @property
    def detection_debug_log(self) -> Path:
        return self.base / "detection_debug.log"

    def ensure(self) -> "AppPaths":
        for p in (self.base, self.backups, self.exports, self.logs):
            p.mkdir(parents=True, exist_ok=True)
        return self


def get_paths(base: Path | str | None = None) -> AppPaths:
    return AppPaths(Path(base) if base else default_base_dir()).ensure()
