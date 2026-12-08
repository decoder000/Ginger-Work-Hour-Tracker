"""Lightweight Mock Ginger 2025 Sandbox windows for Test Mode.

Allows verifying multi-window focus switching (up to 5 concurrent windows),
hover-ignoring, mouse clicks/drags/wheel, and Ctrl+T / Ctrl+A / Ctrl+D
through the real Windows low-level hooks even when Ginger 2025 has no live
tasks available.
"""

from __future__ import annotations

import ctypes
import sys
import tkinter as tk
from typing import Callable

from .theme import resolve_typography

MAX_SANDBOX_WINDOWS = 5

_BG = "#191919"
_CANVAS_BG = "#222222"
_BORDER = "#2E2E2E"
_TEXT = "#F3F3F3"
_MUTED = "#8E8E8E"
_CYAN = "#3B82F6"
_GREEN = "#22C55E"


def _toplevel_hwnd(win: tk.Toplevel) -> int:
    if sys.platform != "win32":
        return int(win.winfo_id())
    win.update_idletasks()
    wid = int(win.winfo_id())
    parent = int(ctypes.windll.user32.GetParent(wid) or 0)
    return parent or wid


class SandboxWindowManager:
    """Manages 1..5 mock ``Ginger 2025`` practice windows during Test Mode."""

    def __init__(
        self,
        root: tk.Tk,
        sandbox_hwnds: set[int],
        on_change: Callable[[], None] | None = None,
    ) -> None:
        self.root = root
        self.sandbox_hwnds = sandbox_hwnds
        self.on_change = on_change or (lambda: None)
        self._windows: dict[int, tk.Toplevel] = {}
        self._seq = 0

    @property
    def count(self) -> int:
        return len(self._windows)

    def spawn(self, title_prefix: str = "Ginger 2025") -> int | None:
        if len(self._windows) >= MAX_SANDBOX_WINDOWS:
            return None
        self._seq += 1
        idx = self._seq
        win = tk.Toplevel(self.root)
        # Title intentionally includes the configured title pattern (default
        # "Ginger 2025") so ForegroundDetector matches it like a real window.
        win.title(f"{title_prefix} - Test Sandbox #{idx}")
        offset = 36 * ((idx - 1) % MAX_SANDBOX_WINDOWS)
        win.geometry(f"420x250+{120 + offset}+{140 + offset}")
        win.configure(bg=_BG)

        ty = resolve_typography(win)
        header = tk.Label(
            win,
            text=(
                f"Practice Map Canvas #{idx}  ·  Hover = ignored  ·  "
                "Click / Drag / Wheel / Keys = Active"
            ),
            font=ty.ui_medium,
            fg=_TEXT,
            bg=_BG,
            anchor="w",
            padx=12,
            pady=8,
        )
        header.pack(fill="x")

        canvas = tk.Canvas(
            win,
            bg=_CANVAS_BG,
            highlightthickness=1,
            highlightbackground=_BORDER,
            cursor="crosshair",
        )
        canvas.pack(fill="both", expand=True, padx=12, pady=(0, 6))

        # Draw a subtle map polygon for visual drag/pan feedback.
        poly = canvas.create_polygon(
            90, 55, 210, 35, 310, 95, 250, 155, 115, 140,
            outline=_CYAN, fill="#1E293B", width=2,
        )
        hint_var = tk.StringVar(
            value="Try: move cursor (stays Idle) · drag polygon · Ctrl+T · Ctrl+A · Ctrl+D"
        )
        tk.Label(
            win,
            textvariable=hint_var,
            font=ty.caption_small,
            fg=_MUTED,
            bg=_BG,
            anchor="w",
            padx=12,
            pady=4,
        ).pack(fill="x")

        drag_origin: list[int | None] = [None, None]

        def _on_press(ev) -> None:
            drag_origin[0], drag_origin[1] = ev.x, ev.y
            hint_var.set(f"Mouse button down at ({ev.x}, {ev.y}) -> Active work")

        def _on_drag(ev) -> None:
            if drag_origin[0] is not None and drag_origin[1] is not None:
                dx, dy = ev.x - drag_origin[0], ev.y - drag_origin[1]
                canvas.move(poly, dx, dy)
            drag_origin[0], drag_origin[1] = ev.x, ev.y
            canvas.itemconfigure(poly, outline=_GREEN)
            hint_var.set(f"Dragging map vertex ({ev.x}, {ev.y}) -> Active work")

        def _on_release(_ev) -> None:
            drag_origin[0], drag_origin[1] = None, None
            canvas.itemconfigure(poly, outline=_CYAN)

        def _on_hover(ev) -> None:
            if drag_origin[0] is None:
                hint_var.set(f"Plain hover ({ev.x}, {ev.y}) -> Ignored (never counts as Active)")

        canvas.bind("<ButtonPress-1>", _on_press)
        canvas.bind("<B1-Motion>", _on_drag)
        canvas.bind("<ButtonRelease-1>", _on_release)
        canvas.bind("<Motion>", _on_hover)

        hwnd = _toplevel_hwnd(win)
        self.sandbox_hwnds.add(hwnd)
        self._windows[hwnd] = win

        def _on_close() -> None:
            self.sandbox_hwnds.discard(hwnd)
            self._windows.pop(hwnd, None)
            try:
                win.destroy()
            finally:
                self.on_change()

        win.protocol("WM_DELETE_WINDOW", _on_close)
        self.on_change()
        return hwnd

    def close_all(self) -> None:
        for hwnd, win in list(self._windows.items()):
            self.sandbox_hwnds.discard(hwnd)
            try:
                win.destroy()
            except tk.TclError:
                pass
        self._windows.clear()
        self.on_change()
