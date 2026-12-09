"""Layer 1 — Full Multi-Window Win32 Enumeration.

Enumerates all visible top-level windows and owned child/popup windows
belonging to ``ginger-2025.exe`` PIDs (or configured process/title overrides)
on a background worker thread. Tracks per-HWND window titles, class names,
bounding rectangles, child controls, and owned modal popups so multi-window
and background workflows remain isolated and accurate with zero UI lag.
"""

from __future__ import annotations

import ntpath
import os
import time
from dataclasses import dataclass
from typing import Sequence

from .config import DEFAULT_PROCESS_NAME
from .focus import (
    FocusSnapshot,
    WindowInfo,
    WindowRegistry,
    hwnd_key,
    window_matches,
)
from .win32_input import (
    IS_WINDOWS,
    RawChildControl,
    RawWindowRecord,
    WindowBackend,
    _Win32WindowBackend,
)

Rect = tuple[int, int, int, int]

DIALOG_CLASS_NAMES = frozenset(
    {
        "#32770",
        "qdialog",
        "qmessagebox",
        "qprogressdialog",
        "qinputdialog",
        "dialog",
        "modaldialog",
    }
)


def rect_size(rect: Rect) -> tuple[int, int]:
    left, top, right, bottom = rect
    return max(0, right - left), max(0, bottom - top)


def rect_area(rect: Rect) -> int:
    w, h = rect_size(rect)
    return w * h


def rect_contains(rect: Rect, x: int, y: int) -> bool:
    left, top, right, bottom = rect
    if right <= left or bottom <= top:
        return False
    return left <= x <= right and top <= y <= bottom


def rect_center_crop(rect: Rect, width_frac: float = 0.72, height_frac: float = 0.62) -> Rect:
    """Return a centered sub-rectangle inside ``rect`` (useful for targeting
    central framework overlays/dialogs inside a large main editor window)."""
    left, top, right, bottom = rect
    w, h = max(0, right - left), max(0, bottom - top)
    if w <= 0 or h <= 0:
        return rect
    cw = max(160, min(w, int(round(w * width_frac))))
    ch = max(100, min(h, int(round(h * height_frac))))
    cx = left + (w - cw) // 2
    cy = top + (h - ch) // 2
    return (cx, cy, cx + cw, cy + ch)


def strip_win32_mnemonic(text: str) -> str:
    """Normalize Win32 button/control labels like ``&Yes`` -> ``Yes`` while
    preserving ``A && B`` -> ``A & B``."""
    if "&" not in text:
        return text.strip()
    sentinel = "\x00"
    cleaned = text.replace("&&", sentinel).replace("&", "").replace(sentinel, "&")
    return cleaned.strip()


@dataclass(frozen=True)
class Win32PopupWindow:
    hwnd: int
    pid: int
    owner_hwnd: int
    title: str
    class_name: str
    rect: Rect = (0, 0, 0, 0)
    child_controls: tuple[RawChildControl, ...] = ()

    @property
    def texts(self) -> tuple[str, ...]:
        out: list[str] = []
        if self.title and self.title.strip():
            out.append(self.title.strip())
        for ctrl in self.child_controls:
            norm = strip_win32_mnemonic(ctrl.text)
            if norm and norm not in out:
                out.append(norm)
        return tuple(out)


@dataclass(frozen=True)
class Win32RootWindow:
    hwnd: int
    pid: int
    window_key: str
    window_label: str
    title: str
    class_name: str
    exe_path: str
    rect: Rect = (0, 0, 0, 0)
    is_foreground: bool = False
    focused_hwnd: int = 0
    popups: tuple[Win32PopupWindow, ...] = ()
    child_controls: tuple[RawChildControl, ...] = ()

    @property
    def all_win32_texts(self) -> tuple[str, ...]:
        out: list[str] = []
        if self.title and self.title.strip():
            out.append(self.title.strip())
        for pop in self.popups:
            for t in pop.texts:
                if t not in out:
                    out.append(t)
        for ctrl in self.child_controls:
            norm = strip_win32_mnemonic(ctrl.text)
            if norm and norm not in out:
                out.append(norm)
        return tuple(out)


@dataclass(frozen=True)
class Win32DesktopSnapshot:
    ts: float
    foreground_hwnd: int
    active_root_hwnd: int
    focus_snapshot: FocusSnapshot
    windows: tuple[Win32RootWindow, ...] = ()

    def by_hwnd(self, hwnd: int) -> Win32RootWindow | None:
        for w in self.windows:
            if w.hwnd == hwnd:
                return w
            for p in w.popups:
                if p.hwnd == hwnd:
                    return w
        return None


def _looks_like_dialog_record(rec: RawWindowRecord) -> bool:
    if rec.is_dialog_frame:
        return True
    cls_l = (rec.class_name or "").strip().casefold()
    if cls_l in DIALOG_CLASS_NAMES or "dialog" in cls_l or "messagebox" in cls_l:
        return True
    return False


class Win32MultiWindowEnumerator:
    """Layer 1 multi-window enumerator running on the background worker thread."""

    def __init__(
        self,
        title_patterns: Sequence[str] | None = None,
        process_names: Sequence[str] | None = None,
        backend: WindowBackend | None = None,
        registry: WindowRegistry | None = None,
        sandbox_hwnds: set[int] | None = None,
    ) -> None:
        self.title_patterns: list[str] = [] if title_patterns is None else list(title_patterns)
        self.process_names: list[str] = (
            [DEFAULT_PROCESS_NAME] if process_names is None else list(process_names)
        )
        self.registry = registry if registry is not None else WindowRegistry()
        self._own_pid = os.getpid()
        self.sandbox_hwnds: set[int] = sandbox_hwnds if sandbox_hwnds is not None else set()
        self._backend: WindowBackend = backend or _Win32WindowBackend(
            self._own_pid, self.sandbox_hwnds
        )
        self._use_default_backend = backend is None

    def configure(self, title_patterns: Sequence[str], process_names: Sequence[str]) -> None:
        self.title_patterns = list(title_patterns)
        self.process_names = list(process_names)

    def _read_children(self, rec: RawWindowRecord, limit: int = 48) -> tuple[RawChildControl, ...]:
        if rec.child_controls:
            return rec.child_controls
        reader = getattr(self._backend, "read_child_controls", None)
        if callable(reader):
            try:
                return tuple(reader(rec.hwnd, limit=limit))
            except Exception:
                return ()
        return ()

    def _resolve_owner_chain(
        self,
        rec: RawWindowRecord,
        by_hwnd: dict[int, RawWindowRecord],
    ) -> int:
        """Return the root matching HWND if ``rec`` is owned by one, else 0."""
        cur = rec
        visited = {cur.hwnd}
        root_candidate = 0
        for _ in range(8):
            owner_id = cur.owner_hwnd
            if not owner_id or owner_id in visited:
                break
            visited.add(owner_id)
            owner = by_hwnd.get(owner_id) or self._backend.read_window(owner_id)
            if owner is None or not owner.visible:
                break
            if window_matches(owner.title, owner.exe_path, self.title_patterns, self.process_names):
                root_candidate = owner.hwnd
                cur = owner
            else:
                break
        return root_candidate

    def enumerate(self, now: float | None = None) -> Win32DesktopSnapshot:
        """Enumerate all visible ``ginger-2025.exe`` top-level windows and
        owned/modal popups in a single coherent desktop pass."""
        ts = time.time() if now is None else now
        if self._use_default_backend and not IS_WINDOWS:
            return Win32DesktopSnapshot(
                ts=ts,
                foreground_hwnd=0,
                active_root_hwnd=0,
                focus_snapshot=FocusSnapshot(focused=False),
                windows=(),
            )

        fg_hwnd = int(self._backend.foreground_hwnd() or 0)
        visible = self._backend.list_visible_windows()
        by_hwnd: dict[int, RawWindowRecord] = {r.hwnd: r for r in visible}
        if fg_hwnd and fg_hwnd not in by_hwnd:
            fg_rec = self._backend.read_window(fg_hwnd)
            if fg_rec is not None and fg_rec.visible:
                by_hwnd[fg_hwnd] = fg_rec
                visible = [*visible, fg_rec]

        # Collect all visible records belonging to matching Ginger PIDs/titles.
        matching_records: list[RawWindowRecord] = []
        matching_pids: set[int] = set()
        for rec in visible:
            if window_matches(rec.title, rec.exe_path, self.title_patterns, self.process_names):
                matching_records.append(rec)
                if rec.pid > 0 and rec.hwnd not in self.sandbox_hwnds:
                    matching_pids.add(rec.pid)

        # Also include visible modal popups belonging to matching Ginger PIDs
        # even if title-only matching was used and the popup title differs.
        seen_matching_hwnds = {r.hwnd for r in matching_records}
        for rec in visible:
            if rec.hwnd in seen_matching_hwnds:
                continue
            if rec.pid in matching_pids and not rec.is_tool_window:
                matching_records.append(rec)
                seen_matching_hwnds.add(rec.hwnd)
            elif rec.owner_hwnd and rec.owner_hwnd in seen_matching_hwnds:
                matching_records.append(rec)
                seen_matching_hwnds.add(rec.hwnd)

        # Partition matching records into root windows vs owned/modal popups.
        prelim_roots: dict[int, RawWindowRecord] = {}
        popup_owner_map: dict[int, tuple[RawWindowRecord, int]] = {}

        for rec in matching_records:
            if rec.is_tool_window:
                continue
            owner_root = self._resolve_owner_chain(rec, by_hwnd)
            if owner_root and owner_root != rec.hwnd:
                popup_owner_map[rec.hwnd] = (rec, owner_root)
            else:
                prelim_roots[rec.hwnd] = rec

        # Secondary pass: if a record on the same non-sandbox PID has no
        # explicit GW_OWNER, check if it is clearly a modal dialog frame
        # (#32770 / QDialog / QMessageBox / WS_EX_DLGMODALFRAME) while another
        # main root window exists on that PID.
        by_pid_roots: dict[int, list[RawWindowRecord]] = {}
        for r in prelim_roots.values():
            if r.pid > 0 and r.hwnd not in self.sandbox_hwnds:
                by_pid_roots.setdefault(r.pid, []).append(r)

        for pid, pid_recs in by_pid_roots.items():
            if len(pid_recs) < 2:
                continue
            non_dialogs = [r for r in pid_recs if not _looks_like_dialog_record(r)]
            dialogs = [r for r in pid_recs if _looks_like_dialog_record(r)]
            if non_dialogs and dialogs:
                # Attach unowned dialog to the primary (largest-area or focused) root on same PID
                primary = next(
                    (r for r in non_dialogs if r.hwnd == fg_hwnd),
                    max(non_dialogs, key=lambda r: rect_area(r.rect)),
                )
                for d in dialogs:
                    prelim_roots.pop(d.hwnd, None)
                    popup_owner_map[d.hwnd] = (d, primary.hwnd)

        # Build popup lists per root HWND (reading child controls on popups).
        popups_by_root: dict[int, list[Win32PopupWindow]] = {h: [] for h in prelim_roots}
        popup_to_root_hwnd: dict[int, int] = {}
        for pop_hwnd, (pop_rec, root_hwnd) in popup_owner_map.items():
            # Resolve chained popups (popup owned by popup owned by root)
            target_root = root_hwnd
            hops = 0
            while target_root not in prelim_roots and target_root in popup_owner_map and hops < 6:
                target_root = popup_owner_map[target_root][1]
                hops += 1
            if target_root not in prelim_roots:
                # Orphaned popup with no visible main window: promote to root
                prelim_roots[pop_rec.hwnd] = pop_rec
                popups_by_root.setdefault(pop_rec.hwnd, [])
                continue
            children = self._read_children(pop_rec, limit=48)
            popups_by_root.setdefault(target_root, []).append(
                Win32PopupWindow(
                    hwnd=pop_rec.hwnd,
                    pid=pop_rec.pid,
                    owner_hwnd=target_root,
                    title=pop_rec.title,
                    class_name=pop_rec.class_name,
                    rect=pop_rec.rect,
                    child_controls=children,
                )
            )
            popup_to_root_hwnd[pop_hwnd] = target_root

        # Determine which root HWND currently owns foreground focus (if any).
        active_root_hwnd = 0
        if fg_hwnd in prelim_roots:
            active_root_hwnd = fg_hwnd
        elif fg_hwnd in popup_to_root_hwnd:
            active_root_hwnd = popup_to_root_hwnd[fg_hwnd]

        # Register stable W1..Wn slot labels and assemble WindowInfo + Win32RootWindow.
        win_infos: list[WindowInfo] = []
        raw_roots_ordered: list[tuple[str, str, RawWindowRecord]] = []
        for root_hwnd, rec in prelim_roots.items():
            key = hwnd_key(root_hwnd)
            display_title = rec.title or ntpath.basename(rec.exe_path.replace("/", "\\"))
            label = self.registry.register(key, display_title)
            raw_roots_ordered.append((key, label, rec))

        self.registry.sync_live_keys(k for k, _, _ in raw_roots_ordered)
        raw_roots_ordered.sort(
            key=lambda item: int(item[1][1:]) if item[1][1:].isdigit() else 999
        )

        root_windows: list[Win32RootWindow] = []
        for key, label, rec in raw_roots_ordered:
            pops = tuple(popups_by_root.get(rec.hwnd, ()))
            is_fg = rec.hwnd == active_root_hwnd
            # Read top-level Win32 child controls on the active window (or any window with popups)
            root_children = (
                self._read_children(rec, limit=48) if (is_fg or pops or rec.child_controls) else ()
            )
            win_infos.append(
                WindowInfo(
                    hwnd=rec.hwnd,
                    pid=rec.pid,
                    title=rec.title,
                    exe_path=rec.exe_path,
                    window_key=key,
                    window_label=label,
                    class_name=rec.class_name,
                    rect=rec.rect,
                    popup_count=len(pops),
                )
            )
            root_windows.append(
                Win32RootWindow(
                    hwnd=rec.hwnd,
                    pid=rec.pid,
                    window_key=key,
                    window_label=label,
                    title=rec.title,
                    class_name=rec.class_name,
                    exe_path=rec.exe_path,
                    rect=rec.rect,
                    is_foreground=is_fg,
                    focused_hwnd=fg_hwnd if is_fg else 0,
                    popups=pops,
                    child_controls=root_children,
                )
            )

        matches_tuple = tuple(win_infos)
        if active_root_hwnd:
            active_root = next(w for w in root_windows if w.hwnd == active_root_hwnd)
            fg_rec = by_hwnd.get(fg_hwnd)
            focus_snap = FocusSnapshot(
                focused=True,
                hwnd=active_root.hwnd,
                window_key=active_root.window_key,
                window_label=active_root.window_label,
                title=active_root.title or (fg_rec.title if fg_rec else ""),
                exe_path=active_root.exe_path,
                matching_windows=matches_tuple,
            )
        else:
            fg_rec = by_hwnd.get(fg_hwnd) if fg_hwnd else None
            focus_snap = FocusSnapshot(
                focused=False,
                hwnd=fg_rec.hwnd if fg_rec else 0,
                title=fg_rec.title if fg_rec else "",
                exe_path=fg_rec.exe_path if fg_rec else "",
                matching_windows=matches_tuple,
            )

        return Win32DesktopSnapshot(
            ts=ts,
            foreground_hwnd=fg_hwnd,
            active_root_hwnd=active_root_hwnd,
            focus_snapshot=focus_snap,
            windows=tuple(root_windows),
        )
