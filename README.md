# Ginger Tracker

A sleek, offline Windows session and map-completion tracker for **Ginger 2025**, built with Python and SQLite.

## Key Capabilities

- **Process-Based Multi-Window Detection (`ginger-2025.exe`)**: Inspects the foreground window's owning Windows process executable (`GetWindowThreadProcessId` + `QueryFullProcessImageNameW`), treating any window owned by **`ginger-2025.exe`** (case-insensitive) as a valid Ginger 2025 window regardless of window title. Supports 3 to 5+ concurrent `ginger-2025.exe` windows (`W1`, `W2`, `W3`, ...) while tracking active work time and hotkeys strictly on whichever `ginger-2025.exe` window currently holds foreground focus. Includes configurable **Target Exe** and **Title Override** settings in the Details panel.
- **Hover-Free Active Work Detection**:
  - **Counts**: Physical key presses, mouse button down/up clicks, mouse drags (movement while any button is held, such as panning or editing polygon vertices), and mouse wheel scrolling.
  - **Ignored**: Plain cursor hover/movement with no mouse button held, key releases, synthetic/injected input, and all input while Ginger 2025 is not the active foreground window.
- **Non-Intrusive Workflow Hotkeys** (observed via Win32 low-level hooks and passed through via `CallNextHookEx` without interfering with Ginger 2025):
  - `Ctrl+T` — Record a topology check on the focused Ginger window's task.
  - `Ctrl+A` — Record a submitted map (`+1`) with timestamp, topology flag, and cycle duration (1.5 s debounce).
  - `Ctrl+D` — Start the next task cycle manually (or automatically after 1.5 s when **Auto-DL** is enabled).
- **Commercial Windows 11 Utility UI (Persisted Dark & Light Themes)**:
  - **Authentic Native Chrome & High-DPI**: Real Win32 frame (Windows 11 rounded corners, DWM drop shadow, Snap Layouts, Per-Monitor v2 High-DPI) with seamless DWM caption color sync (`#191919` Dark / `#F9F9FB` Light) and a 4x-supersampled vector chronometer icon.
  - **Compact Main Bar**: 8 px vector status dot + muted status label (`Active`, `Idle`, `Paused`, `Unfocused`), crisp tabular timer (`00:00:00`), 1 px vertical hairline dividers, factual `0 maps · --/hr` telemetry, 2 px bottom worktime progress hairline, subtle `Undo` and `Pause` buttons, checkbox-style `Auto-DL` toggle, and vector `Details` chevron toggle.
  - **Session Tab**: Worktime goal header (`HH:MM:SS / HH:MM:SS`, `%`, remaining time), 2x2 hairline-divided stat grid (`Active Time`, `Idle / Unfocused`, `Avg Cycle`, `Topology %`), live `ginger-2025.exe` window slots, `Flag Last as Rework`, `Copy Summary`, `Export CSV`, and muted danger-text **`Reset Session`** (with inline confirmation + automatic pre-reset SQLite backup).
  - **Preferences Tab**: Right-aligned form rows for **Dark / Light** theme, `Target Process` (default `ginger-2025.exe`) + `Title` override & `Test`, `Daily Target Hours` (decimals such as `6.5` or `0` to disable), `Idle (min)`, `Auto-DL (s)`, and isolated `Test Mode`.
- **Safe Persistence (`%LOCALAPPDATA%\GingerTracker`)**:
  - SQLite WAL mode with `synchronous=FULL`, atomic `BEGIN IMMEDIATE` transactions, 2 s heartbeat snapshots for crash recovery, rotating online backups, automatic corruption restore, and atomic CSV exports.

## Run

```powershell
python -m ginger_tracker                   # launch the floating dark-mode bar
python -m ginger_tracker --test-mode       # launch in isolated Test Mode
python -m ginger_tracker --summary         # print formatted shift summary
python -m ginger_tracker --report --json   # print daily metrics as JSON
python -m ginger_tracker --backup          # create a manual backup snapshot
python -m ginger_tracker --export          # export CSVs to %LOCALAPPDATA%\GingerTracker\exports
python -m unittest discover -s tests -t .  # run unit test suite
```

## Build `GingerTracker.exe` & `GingerTrackerSetup.exe`

```powershell
# 1. Install PyInstaller once in your build Python environment
python -m pip install --upgrade pyinstaller

# 2. Build dist\GingerTracker\GingerTracker.exe (and dist\GingerTrackerSetup.exe if Inno Setup 6 is installed)
powershell -ExecutionPolicy Bypass -File .\build.ps1
```

- `build.ps1` regenerates `assets\ginger_tracker.ico`, runs the full unit test suite, packages `dist\GingerTracker\GingerTracker.exe` via `GingerTracker.spec`, and compiles `installer.iss` if Inno Setup 6 (`ISCC.exe`) is installed.
- `installer.iss` builds `dist\GingerTrackerSetup.exe`, installs to `{autopf}\GingerTracker`, adds a Start Menu shortcut and a default-enabled Desktop shortcut (`{autodesktop}\GingerTracker`), and preserves `%LOCALAPPDATA%\GingerTracker` across upgrades and uninstalls unless explicitly removed.
