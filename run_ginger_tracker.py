"""Standalone frozen-executable launcher for PyInstaller (GingerTracker.exe)."""

from __future__ import annotations

import io
import sys


def _ensure_streams() -> None:
    if sys.stdout is None:
        sys.stdout = io.StringIO()
    if sys.stderr is None:
        sys.stderr = io.StringIO()


if __name__ == "__main__":
    _ensure_streams()
    from ginger_tracker.__main__ import main

    raise SystemExit(main())
