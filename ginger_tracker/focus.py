"""Pure foreground-window matching and multi-window slot registry.

Primary detection checks the foreground window's owning process executable name
(case-insensitive, default ``ginger-2025.exe``), with an optional window-title
substring override for custom or test windows.

Supports 3 to 5 (or more) concurrent ``ginger-2025.exe`` windows:
* Every matching top-level HWND gets a stable ``window_key`` (``hwnd:<hex>``)
  and human-friendly slot label (``W1``, ``W2``, ``W3``, ...).
* Only the single currently focused foreground window is considered active at
  any instant.
"""

from __future__ import annotations

import ntpath
from dataclasses import dataclass
from typing import Iterable, Sequence


def normalize_exe_name(exe_path: str | None) -> str:
    """Extract lowercase executable filename (e.g. ``ginger-2025.exe``) from
    any Windows or POSIX path."""
    if not exe_path:
        return ""
    cleaned = exe_path.strip().strip('"').replace("/", "\\")
    return ntpath.basename(cleaned).casefold()


def exe_matches(exe_path: str | None, process_names: Sequence[str]) -> bool:
    """Case-insensitive executable match against ``process_names``.

    Accepts either ``ginger-2025.exe`` or ``ginger-2025`` in ``process_names``
    and matches full paths such as ``C:\\Program Files\\Ginger\\GINGER-2025.EXE``
    without falsely matching unrelated executables like ``ginger-2025-helper.exe``.
    """
    exe = normalize_exe_name(exe_path)
    if not exe or not process_names:
        return False
    stem = exe[:-4] if exe.endswith(".exe") else exe
    for candidate in process_names:
        norm = normalize_exe_name(candidate)
        if not norm:
            continue
        norm_stem = norm[:-4] if norm.endswith(".exe") else norm
        if exe == norm or stem == norm_stem:
            return True
    return False


def title_matches(title: str | None, title_patterns: Sequence[str]) -> bool:
    """Case-insensitive window-title substring check (optional override)."""
    title_l = (title or "").casefold()
    if not title_l or not title_patterns:
        return False
    return any(p.strip().casefold() in title_l for p in title_patterns if p and p.strip())


def window_matches(
    title: str | None,
    exe_path: str | None,
    title_patterns: Sequence[str],
    process_names: Sequence[str],
) -> bool:
    """Return True when the window belongs to a configured target executable
    (primary check, e.g. ``ginger-2025.exe``) OR matches a configured title
    override pattern."""
    if exe_matches(exe_path, process_names):
        return True
    if title_matches(title, title_patterns):
        return True
    return False


def hwnd_key(hwnd: int) -> str:
    return f"hwnd:{int(hwnd):x}" if hwnd else ""


@dataclass(frozen=True)
class WindowInfo:
    hwnd: int
    pid: int
    title: str
    exe_path: str = ""
    window_key: str = ""
    window_label: str = ""
    class_name: str = ""
    rect: tuple[int, int, int, int] = (0, 0, 0, 0)
    popup_count: int = 0

    @property
    def exe_name(self) -> str:
        if not self.exe_path:
            return ""
        return ntpath.basename(self.exe_path.replace("/", "\\"))


@dataclass(frozen=True)
class FocusSnapshot:
    focused: bool
    hwnd: int = 0
    window_key: str = ""
    window_label: str = ""
    title: str = ""
    exe_path: str = ""
    matching_windows: tuple[WindowInfo, ...] = ()

    @property
    def matching_count(self) -> int:
        return len(self.matching_windows)


UNFOCUSED_SNAPSHOT = FocusSnapshot(focused=False)


class WindowRegistry:
    """Assigns stable slot labels (W1, W2, ...) to concurrent Ginger windows."""

    def __init__(self) -> None:
        self._slots_by_key: dict[str, int] = {}
        self._titles_by_key: dict[str, str] = {}

    def register(self, key: str, title: str = "") -> str:
        if not key:
            return ""
        slot = self._slots_by_key.get(key)
        if slot is None:
            used = set(self._slots_by_key.values())
            slot = 1
            while slot in used:
                slot += 1
            self._slots_by_key[key] = slot
        if title:
            self._titles_by_key[key] = title
        return f"W{slot}"

    def label_for(self, key: str) -> str:
        slot = self._slots_by_key.get(key)
        return f"W{slot}" if slot is not None else ""

    def sync_live_keys(self, live_keys: Iterable[str]) -> list[str]:
        """Remove closed windows and return the keys that disappeared."""
        live = set(live_keys)
        closed = [k for k in list(self._slots_by_key) if k not in live]
        for k in closed:
            self._slots_by_key.pop(k, None)
            self._titles_by_key.pop(k, None)
        return closed

    def active_slots(self) -> list[tuple[str, str, str]]:
        """Return ``[(window_key, label, last_title), ...]`` sorted by slot."""
        items = sorted(self._slots_by_key.items(), key=lambda kv: kv[1])
        return [(k, f"W{slot}", self._titles_by_key.get(k, "")) for k, slot in items]
