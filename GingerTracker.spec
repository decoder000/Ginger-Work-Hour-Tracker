# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller onedir spec producing dist/GingerTracker/GingerTracker.exe.

Includes bundled icon/assets and standard-library SQLite + Tkinter runtimes.
All mutable user data (SQLite DB, backups, exports, logs) is stored at runtime
under %LOCALAPPDATA%\\GingerTracker, never inside the installation folder.
"""

from pathlib import Path

ROOT = Path(SPECPATH).resolve()
ICON_PATH = ROOT / "assets" / "ginger_tracker.ico"

datas = []
if ICON_PATH.exists():
    datas.append((str(ICON_PATH), "assets"))

a = Analysis(
    [str(ROOT / "run_ginger_tracker.py")],
    pathex=[str(ROOT)],
    binaries=[],
    datas=datas,
    hiddenimports=[
        "sqlite3",
        "tkinter",
        "tkinter.ttk",
        "ctypes",
        "ctypes.wintypes",
        "uuid",
        "importlib",
        "ginger_tracker.win32_enum",
        "ginger_tracker.uia_reader",
        "ginger_tracker.ocr_reader",
        "ginger_tracker.detection",
        "ginger_tracker.worker",
    ],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=["unittest", "test", "pydoc", "doctest"],
    noarchive=False,
)

pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="GingerTracker",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
    disable_windowed_traceback=False,
    icon=str(ICON_PATH) if ICON_PATH.exists() else None,
)

coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    upx_exclude=[],
    name="GingerTracker",
)
