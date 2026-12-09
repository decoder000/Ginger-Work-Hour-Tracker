"""Lightweight Mock Ginger 2025 Sandbox windows for Test Mode.

Allows verifying multi-window focus switching (up to 5 concurrent windows),
hover-ignoring, mouse clicks/drags/wheel, and Ctrl+T / Ctrl+A / Ctrl+D
(including realistic Downloading, Confirm Yes/No popup, and Submitting states)
through the real Windows hooks and 3-layer detection engine even when
Ginger 2025 has no live tasks available.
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
    u32 = ctypes.WinDLL("user32", use_last_error=True)
    u32.GetParent.argtypes = [ctypes.wintypes.HWND]
    u32.GetParent.restype = ctypes.wintypes.HWND
    parent = int(u32.GetParent(wid) or 0)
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
        self._task_seq = 100

    @property
    def count(self) -> int:
        return len(self._windows)

    def spawn(self, title_prefix: str = "Ginger 2025") -> int | None:
        if len(self._windows) >= MAX_SANDBOX_WINDOWS:
            return None
        self._seq += 1
        self._task_seq += 1
        idx = self._seq
        base_title = f"{title_prefix} - Test Sandbox #{idx}"
        state: dict[str, object] = {
            "task_id": self._task_seq,
            "confirm_dlg": None,
        }

        win = tk.Toplevel(self.root)
        win.title(f"{base_title} - Task #{state['task_id']}")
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

        def _finish_download() -> None:
            if not win.winfo_exists():
                return
            self._task_seq += 1
            tid = self._task_seq
            state["task_id"] = tid
            win.title(f"{base_title} - Task #{tid}")
            hint_var.set(f"Loaded Task #{tid} · Ready for mapping")
            self.on_change()

        def _on_ctrl_d(_ev=None) -> None:
            win.title(f"{base_title} - Downloading...")
            hint_var.set("Downloading next practice task...")
            self.on_change()
            win.after(220, _finish_download)

        def _on_ctrl_t(_ev=None) -> None:
            hint_var.set("Topology check passed (0 errors)")

        def _finish_submit() -> None:
            if not win.winfo_exists():
                return
            state["task_id"] = None
            win.title(f"{base_title} - No Task Loaded")
            hint_var.set("Submission complete · Press Ctrl+D to load next task")
            self.on_change()

        def _on_ctrl_a(_ev=None) -> None:
            if state["task_id"] is None or state["confirm_dlg"] is not None:
                return
            dlg = tk.Toplevel(win)
            dlg.transient(win)
            dlg.title("Confirm Submission")
            dlg.configure(bg=_BG, padx=14, pady=12)
            dlg.geometry(f"290x110+{win.winfo_rootx() + 65}+{win.winfo_rooty() + 65}")
            state["confirm_dlg"] = dlg

            tk.Label(
                dlg,
                text=f"Are you sure you want to submit Task #{state['task_id']}?",
                font=ty.ui,
                fg=_TEXT,
                bg=_BG,
            ).pack(anchor="w", pady=(0, 12))

            btn_row = tk.Frame(dlg, bg=_BG)
            btn_row.pack(fill="x")

            def _confirm(_e=None) -> None:
                state["confirm_dlg"] = None
                try:
                    dlg.destroy()
                except tk.TclError:
                    pass
                win.title(f"{base_title} - Submitting...")
                hint_var.set("Submitting task...")
                self.on_change()
                win.after(220, _finish_submit)

            def _cancel(_e=None) -> None:
                state["confirm_dlg"] = None
                try:
                    dlg.destroy()
                except tk.TclError:
                    pass
                hint_var.set("Submit cancelled")
                self.on_change()

            tk.Button(btn_row, text="Yes", width=8, command=_confirm).pack(
                side="right", padx=(6, 0)
            )
            tk.Button(btn_row, text="No", width=8, command=_cancel).pack(side="right")
            dlg.bind("<Return>", _confirm)
            dlg.bind("<space>", _confirm)
            dlg.bind("<Escape>", _cancel)
            dlg.protocol("WM_DELETE_WINDOW", _cancel)
            dlg.focus_set()
            self.on_change()

        canvas.bind("<ButtonPress-1>", _on_press)
        canvas.bind("<B1-Motion>", _on_drag)
        canvas.bind("<ButtonRelease-1>", _on_release)
        canvas.bind("<Motion>", _on_hover)
        win.bind("<Control-d>", _on_ctrl_d)
        win.bind("<Control-D>", _on_ctrl_d)
        win.bind("<Control-t>", _on_ctrl_t)
        win.bind("<Control-T>", _on_ctrl_t)
        win.bind("<Control-a>", _on_ctrl_a)
        win.bind("<Control-A>", _on_ctrl_a)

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
