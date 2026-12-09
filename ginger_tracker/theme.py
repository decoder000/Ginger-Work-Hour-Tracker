"""Enterprise Design System for Ginger Tracker (Windows 11 Fluent / Linear / Toggl).

Color & surface discipline
--------------------------
* Dark Theme:
    Canvas ``#191919``, Elevated Surface ``#222222``, Hairline Border ``#2E2E2E``,
    Primary Text ``#F3F3F3``, Secondary Text ``#8E8E8E``, Single Accent ``#3B82F6``.
* Light Theme:
    Canvas ``#F9F9FB``, Elevated Surface ``#FFFFFF``, Hairline Border ``#E4E4E7``,
    Primary Text ``#18181B``, Secondary Text ``#71717A``, Single Accent ``#2563EB``.

Typography discipline
---------------------
* Human-readable sans-serif (``Segoe UI Variable Text`` / ``Segoe UI`` and native
  ``Semibold`` weights instead of synthetic GDI faux-bold) for all labels, status
  text, buttons, tabs, sub-captions, and text inputs.
* Tabular monospace numerals (``Cascadia Mono SemiBold`` / ``Cascadia Mono`` /
  ``Consolas``) strictly where digits need fixed character width (the ``HH:MM:SS``
  timer, primary stat figures, and numeric counts/rates).
"""

from __future__ import annotations

from contextlib import contextmanager
import ctypes
import sys
import tkinter as tk
import tkinter.font as tkfont
from collections.abc import Iterator
from dataclasses import dataclass

from .state_machine import TimerState

SPACE_8 = 8
SPACE_12 = 12
SPACE_16 = 16


@dataclass(frozen=True)
class StatusDotStyle:
    label: str
    dot: str
    hollow: bool = False


@dataclass(frozen=True)
class ThemePalette:
    name: str
    is_dark: bool

    # Core surfaces & 1 px hairline borders
    canvas: str
    elevated: str
    border: str
    hover: str
    active: str

    # Text hierarchy
    text_primary: str
    text_secondary: str
    text_muted: str

    # Single sparing accent (focus ring, active checkbox, worktime progress)
    accent: str

    # Muted destructive text (used sparingly for Reset Session / Rework state)
    danger_text: str
    danger_hover_bg: str

    # Progress track
    track_bg: str

    # Status dot styles
    status: dict[TimerState, StatusDotStyle]

    @property
    def surface(self) -> str:
        return self.canvas


DARK_PALETTE = ThemePalette(
    name="dark",
    is_dark=True,
    canvas="#191919",
    elevated="#222222",
    border="#2E2E2E",
    hover="#252525",
    active="#2C2C2C",
    text_primary="#F3F3F3",
    text_secondary="#8E8E8E",
    text_muted="#6E6E6E",
    accent="#3B82F6",
    danger_text="#E06C75",
    danger_hover_bg="#291E20",
    track_bg="#262626",
    status={
        TimerState.ACTIVE: StatusDotStyle("Active", "#22C55E", hollow=False),
        TimerState.IDLE: StatusDotStyle("Idle", "#E5A13B", hollow=False),
        TimerState.PAUSED: StatusDotStyle("Paused", "#8E8E8E", hollow=False),
        TimerState.UNFOCUSED: StatusDotStyle("Unfocused", "#666666", hollow=True),
        TimerState.STOPPED: StatusDotStyle("Stopped", "#666666", hollow=True),
    },
)

LIGHT_PALETTE = ThemePalette(
    name="light",
    is_dark=False,
    canvas="#F9F9FB",
    elevated="#FFFFFF",
    border="#E4E4E7",
    hover="#F1F1F4",
    active="#E7E7EC",
    text_primary="#18181B",
    text_secondary="#71717A",
    text_muted="#8E8E98",
    accent="#2563EB",
    danger_text="#DC2626",
    danger_hover_bg="#FEF2F2",
    track_bg="#E4E4E7",
    status={
        TimerState.ACTIVE: StatusDotStyle("Active", "#16A34A", hollow=False),
        TimerState.IDLE: StatusDotStyle("Idle", "#D97706", hollow=False),
        TimerState.PAUSED: StatusDotStyle("Paused", "#71717A", hollow=False),
        TimerState.UNFOCUSED: StatusDotStyle("Unfocused", "#9CA3AF", hollow=True),
        TimerState.STOPPED: StatusDotStyle("Stopped", "#9CA3AF", hollow=True),
    },
)


def get_palette(theme_name: str | None) -> ThemePalette:
    if (theme_name or "").strip().casefold() == "light":
        return LIGHT_PALETTE
    return DARK_PALETTE


@dataclass(frozen=True)
class Typography:
    """Resolved ClearType font families: human-readable sans-serif for all
    text/labels/controls and tabular monospace strictly for numerical figures."""

    sans: str
    sans_semibold: str
    mono: str
    mono_semibold: str
    _sans_needs_bold_flag: bool = False
    _mono_needs_bold_flag: bool = False

    # ---- Smooth human-readable sans-serif roles ----
    @property
    def status_text(self) -> tuple:
        return (self.sans_semibold, 9, "bold") if self._sans_needs_bold_flag else (self.sans_semibold, 9)

    @property
    def ui(self) -> tuple:
        return (self.sans, 9)

    @property
    def ui_medium(self) -> tuple:
        return (self.sans_semibold, 9, "bold") if self._sans_needs_bold_flag else (self.sans_semibold, 9)

    @property
    def caption(self) -> tuple:
        return (self.sans, 9)

    @property
    def caption_small(self) -> tuple:
        return (self.sans, 8)

    @property
    def entry_sans(self) -> tuple:
        return (self.sans, 9)

    # ---- Tabular monospace roles (numbers & timers ONLY) ----
    @property
    def timer_hero(self) -> tuple:
        return (self.mono_semibold, 15, "bold") if self._mono_needs_bold_flag else (self.mono_semibold, 15)

    @property
    def num_inline(self) -> tuple:
        return (self.mono_semibold, 10, "bold") if self._mono_needs_bold_flag else (self.mono_semibold, 10)

    @property
    def num_regular(self) -> tuple:
        return (self.mono, 9)

    @property
    def stat_value(self) -> tuple:
        return (self.mono_semibold, 12, "bold") if self._mono_needs_bold_flag else (self.mono_semibold, 12)

    @property
    def entry_mono(self) -> tuple:
        return (self.mono, 9)

    # ---- Responsive per-shape font scaling ----
    def timer_for_shape(self, shape: str) -> tuple:
        size = 21 if shape == "square" else (12 if shape == "compact" else 15)
        return (self.mono_semibold, size, "bold") if self._mono_needs_bold_flag else (self.mono_semibold, size)

    def count_for_shape(self, shape: str) -> tuple:
        size = 12 if shape == "square" else (9 if shape == "compact" else 10)
        return (self.mono_semibold, size, "bold") if self._mono_needs_bold_flag else (self.mono_semibold, size)

    def unit_for_shape(self, shape: str) -> tuple:
        size = 10 if shape == "square" else (8 if shape == "compact" else 9)
        return (self.sans, size)

    def stat_for_shape(self, shape: str) -> tuple:
        size = 12 if shape == "rectangle" else 10
        return (self.mono_semibold, size, "bold") if self._mono_needs_bold_flag else (self.mono_semibold, size)


def _pick_family(families: dict[str, str], candidates: tuple[str, ...]) -> str | None:
    for c in candidates:
        hit = families.get(c.casefold())
        if hit is not None:
            return hit
    return None


def resolve_typography(root: tk.Misc) -> Typography:
    """Select hinted ClearType sans-serif (preferring dedicated ``Semibold``
    subfamilies over synthetic GDI bold) and tabular monospace for digits."""
    try:
        families = {f.casefold(): f for f in tkfont.families(root)}
    except Exception:
        families = {}

    sans = _pick_family(
        families,
        ("Segoe UI Variable Text", "Segoe UI", "Inter", "Calibri", "Arial"),
    ) or "Segoe UI"

    sans_semi = _pick_family(
        families,
        (
            "Segoe UI Variable Text Semibold",
            "Segoe UI Semibold",
            "Inter SemiBold",
        ),
    )
    sans_needs_bold = sans_semi is None
    if sans_semi is None:
        sans_semi = sans

    mono = _pick_family(
        families,
        ("Cascadia Mono", "Consolas", "Lucida Console"),
    ) or "Consolas"

    mono_semi = _pick_family(
        families,
        ("Cascadia Mono SemiBold", "Cascadia Code SemiBold"),
    )
    mono_needs_bold = mono_semi is None
    if mono_semi is None:
        mono_semi = mono

    return Typography(
        sans=sans,
        sans_semibold=sans_semi,
        mono=mono,
        mono_semibold=mono_semi,
        _sans_needs_bold_flag=sans_needs_bold,
        _mono_needs_bold_flag=mono_needs_bold,
    )


def get_dpi_scale(widget: tk.Misc) -> float:
    """Return live display DPI scale factor (1.0 at 96 DPI, 1.25 at 120 DPI, etc.)."""
    try:
        dpi = float(widget.winfo_fpixels("1i"))
        if dpi > 0:
            return max(1.0, min(3.0, dpi / 96.0))
    except Exception:
        pass
    return 1.0


def _hex_to_colorref(hex_color: str) -> int:
    """Convert ``#RRGGBB`` to Win32 ``COLORREF`` (``0x00BBGGRR``)."""
    h = hex_color.lstrip("#")
    r, g, b = int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16)
    return (b << 16) | (g << 8) | r


def enable_windows_high_dpi() -> None:
    """Enable Per-Monitor v2 High-DPI awareness before creating any HWND."""
    if sys.platform != "win32":
        return
    try:
        ctypes.windll.user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
        return
    except Exception:
        pass
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
        return
    except Exception:
        pass
    try:
        ctypes.windll.user32.SetProcessDPIAware()
    except Exception:
        pass


def apply_window_chrome_theme(window: tk.Tk, palette: ThemePalette) -> None:
    """Configure authentic Windows 11 DWM chrome: immersive dark/light mode,
    rounded corners, and exact title-bar caption color matching the app canvas."""
    if sys.platform != "win32":
        return
    try:
        window.update_idletasks()
        wid = int(window.winfo_id())
        hwnd = int(ctypes.windll.user32.GetParent(wid) or 0) or wid
        dwm = ctypes.windll.dwmapi

        dark_val = ctypes.c_int(1 if palette.is_dark else 0)
        for attr in (20, 19):
            dwm.DwmSetWindowAttribute(
                hwnd, attr, ctypes.byref(dark_val), ctypes.sizeof(dark_val)
            )

        corner_pref = ctypes.c_int(2)
        dwm.DwmSetWindowAttribute(
            hwnd, 33, ctypes.byref(corner_pref), ctypes.sizeof(corner_pref)
        )

        cap_color = ctypes.c_uint32(_hex_to_colorref(palette.canvas))
        txt_color = ctypes.c_uint32(_hex_to_colorref(palette.text_primary))
        dwm.DwmSetWindowAttribute(
            hwnd, 35, ctypes.byref(cap_color), ctypes.sizeof(cap_color)
        )
        dwm.DwmSetWindowAttribute(
            hwnd, 36, ctypes.byref(txt_color), ctypes.sizeof(txt_color)
        )
    except Exception:
        pass


@contextmanager
def suspend_window_redraws(window: tk.Tk) -> Iterator[None]:
    """Temporarily suspend Win32 client redraws during an atomic layout/shape
    swap, then invalidate and repaint once cleanly.

    Suspends ``WM_SETREDRAW`` on Tk's inner client container ``winfo_id()``
    (never the top-level frame HWND) so the OS window remains visible without
    DWM fade/flash while eliminating intermediate tearing, flashing, or ghosting.
    """
    if sys.platform != "win32":
        yield
        return
    wid: int | None = None
    try:
        if window.winfo_viewable():
            wid = int(window.winfo_id())
            ctypes.windll.user32.SendMessageW(wid, 0x000B, 0, 0)
    except Exception:
        wid = None
    try:
        yield
    finally:
        if wid is not None:
            try:
                u32 = ctypes.windll.user32
                u32.SendMessageW(wid, 0x000B, 1, 0)
                u32.RedrawWindow(
                    wid, None, None, 0x0004 | 0x0001 | 0x0080 | 0x0100
                )
            except Exception:
                pass
