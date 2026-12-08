"""Commercial Windows 11 desktop UI for Ginger Tracker (Fluent / Linear / Toggl).

Typography, Iconography & Motion
--------------------------------
* Smooth human-readable sans-serif (``Segoe UI Variable Text`` / ``Segoe UI``
  with native ``Semibold`` subfamilies) for all labels, status text, buttons,
  tabs, sub-captions, and process/title inputs.
* Tabular monospace numerals (``Cascadia Mono`` / ``Consolas``) strictly where
  fixed-width digits prevent horizontal jitter (``HH:MM:SS`` timer, counts,
  rates, and numeric inputs).
* Analytical SDF anti-aliased vector icons (``ui_icons.py``) scaled to live
  monitor DPI.
* Lightweight, non-janky ease-out transitions (``anim.py``) for expanding and
  collapsing the Details drawer, switching ``Session`` / ``Preferences`` tabs,
  gliding the worktime progress line, and tactile button press/hover feedback —
  with instant superseding on rapid clicks and zero running timers when idle.
"""

from __future__ import annotations

import logging
import queue
import tkinter as tk
from dataclasses import replace

from .anim import AnimationController, ClockFn, lerp_hex
from .export import export_files
from .focus import UNFOCUSED_SNAPSHOT, FocusSnapshot
from .input_rules import Hotkey
from .paths import AppPaths, resource_path
from .sandbox import MAX_SANDBOX_WINDOWS, SandboxWindowManager
from .state_machine import TimerState
from .storage import Storage
from .summary import format_shift_summary
from .theme import (
    SPACE_8,
    SPACE_12,
    ThemePalette,
    Typography,
    apply_window_chrome_theme,
    enable_windows_high_dpi,
    get_dpi_scale,
    get_palette,
    resolve_typography,
)
from .timeutil import fmt_duration, fmt_hms
from .tracker import Tracker
from .ui_icons import IconCache
from .win32_input import MAX_HOOK_QUEUE, ForegroundDetector, HookEvent, InputHookThread

log = logging.getLogger(__name__)

PUMP_MS = 50         # drain hook queue & check foreground window
TICK_MS = 500        # advance timer state machine & auto-download timers
REFRESH_MS = 500     # redraw changed labels smoothly

DRAWER_ANIM_MS = 155
TAB_ANIM_MS = 105
BTN_HOVER_MS = 75
BTN_PRESS_MS = 95
PROGRESS_ANIM_MS = 120

TAB_SESSION = "session"
TAB_PREFERENCES = "preferences"
# Backwards-compatible aliases
TAB_OVERVIEW = TAB_SESSION
TAB_SETTINGS = TAB_PREFERENCES

HOTKEY_LABELS = {
    Hotkey.TOPOLOGY_CHECK: "Ctrl+T",
    Hotkey.SUBMIT_MAP: "Ctrl+A",
    Hotkey.NEW_TASK: "Ctrl+D",
}


def _fmt_num(val: float) -> str:
    txt = f"{val:.2f}".rstrip("0").rstrip(".")
    return txt or "0"


class StatusDot(tk.Label):
    """Anti-aliased 10 px vector status dot rendered via :class:`IconCache`."""

    def __init__(self, master: tk.Misc, icons: IconCache, bg: str) -> None:
        super().__init__(master, bg=bg, bd=0, highlightthickness=0)
        self._icons = icons
        self._bg = bg
        self._state_key: tuple[str, bool] | None = None
        self.set_state("#666666", hollow=True)

    def set_state(self, color: str, hollow: bool) -> None:
        key = (color, hollow)
        if key == self._state_key:
            return
        self._state_key = key
        kind = "dot_hollow" if hollow else "dot_solid"
        img = self._icons.get(kind, 10, color, self._bg)
        self.configure(image=img)
        self.image = img  # type: ignore[attr-defined]


class GhostButton(tk.Label):
    """Restrained ghost / subtle button with tactile press/hover transitions,
    optional anti-aliased vector icon, and 1 px muted hairline border."""

    def __init__(
        self,
        master: tk.Misc,
        text: str,
        command,
        *,
        bg: str,
        fg: str,
        hover_bg: str,
        active_bg: str | None = None,
        border: str | None = None,
        icons: IconCache | None = None,
        icon_kind: str | None = None,
        icon_px: int = 13,
        anims: AnimationController | None = None,
        padx: int = 9,
        pady: int = 4,
        font=("Segoe UI", 9),
    ) -> None:
        bd_col = border if border is not None else bg
        display_text = f" {text}" if (icon_kind and text) else text
        super().__init__(
            master,
            text=display_text,
            compound="left" if icon_kind else "none",
            bg=bg,
            fg=fg,
            padx=padx,
            pady=pady,
            font=font,
            cursor="hand2",
            highlightthickness=1 if border is not None else 0,
            highlightbackground=bd_col,
            highlightcolor=bd_col,
        )
        self._command = command
        self._bg = bg
        self._fg = fg
        self._hover_bg = hover_bg
        self._active_bg = active_bg or hover_bg
        self._border = border
        self._raw_text = text
        self._icons = icons
        self._icon_kind = icon_kind
        self._icon_px = icon_px
        self._anims = anims
        self._anim_key = f"btn:{id(self)}"
        self._rendered_bg = bg
        self._rendered_fg = fg
        self._hovered = False
        self._pressed = False
        self._paint(bg, fg)
        self.bind("<Enter>", self._on_enter)
        self.bind("<Leave>", self._on_leave)
        self.bind("<ButtonPress-1>", self._on_press)
        self.bind("<ButtonRelease-1>", self._on_release)

    def _target_bg(self) -> str:
        if self._pressed:
            return self._active_bg
        if self._hovered:
            return self._hover_bg
        return self._bg

    def _paint(self, bg_col: str, fg_col: str | None = None) -> None:
        fg_use = self._fg if fg_col is None else fg_col
        self._rendered_bg = bg_col
        self._rendered_fg = fg_use
        display_text = (
            f" {self._raw_text}" if (self._icon_kind and self._raw_text) else self._raw_text
        )
        cfg: dict[str, object] = {"bg": bg_col, "fg": fg_use, "text": display_text}
        if self._border is not None:
            cfg["highlightbackground"] = self._border
            cfg["highlightcolor"] = self._border
        if self._icons is not None and self._icon_kind:
            img = self._icons.get(self._icon_kind, self._icon_px, fg_use, bg_col)
            cfg["image"] = img
            cfg["compound"] = "left"
            self.image = img  # type: ignore[attr-defined]
        self.configure(**cfg)

    def _transition_to(self, target_bg: str, duration_ms: float, target_fg: str | None = None) -> None:
        end_fg = self._fg if target_fg is None else target_fg
        start_bg = self._rendered_bg
        start_fg = self._rendered_fg
        if self._anims is None or (start_bg == target_bg and start_fg == end_fg):
            if self._anims is not None:
                self._anims.cancel(self._anim_key)
            self._paint(target_bg, end_fg)
            return

        def _step(t: float) -> None:
            self._paint(lerp_hex(start_bg, target_bg, t), lerp_hex(start_fg, end_fg, t))

        self._anims.start(self._anim_key, duration_ms, _step)

    def set_style(
        self,
        bg: str,
        fg: str,
        hover_bg: str,
        active_bg: str | None = None,
        border: str | None = None,
        text: str | None = None,
        icon_kind: str | None = None,
        animate: bool = False,
        duration_ms: float = TAB_ANIM_MS,
    ) -> None:
        act = active_bg or hover_bg
        new_text = self._raw_text if text is None else text
        new_border = self._border if border is None else border
        new_icon = self._icon_kind if icon_kind is None else icon_kind
        if (bg, fg, hover_bg, act, new_border, new_text, new_icon) == (
            self._bg,
            self._fg,
            self._hover_bg,
            self._active_bg,
            self._border,
            self._raw_text,
            self._icon_kind,
        ):
            return
        self._bg = bg
        self._fg = fg
        self._hover_bg = hover_bg
        self._active_bg = act
        self._border = new_border
        self._raw_text = new_text
        self._icon_kind = new_icon
        dest_bg = self._target_bg()
        if animate and self._anims is not None:
            self._transition_to(dest_bg, duration_ms, target_fg=fg)
        else:
            if self._anims is not None:
                self._anims.cancel(self._anim_key)
            self._paint(dest_bg, fg)

    def _on_enter(self, _ev=None) -> None:
        self._hovered = True
        if not self._pressed:
            self._transition_to(self._hover_bg, BTN_HOVER_MS)

    def _on_leave(self, _ev=None) -> None:
        self._hovered = False
        self._pressed = False
        self._transition_to(self._bg, BTN_HOVER_MS)

    def _on_press(self, _ev=None) -> None:
        self._pressed = True
        if self._anims is not None:
            self._anims.cancel(self._anim_key)
        # Immediate tactile press response (0 ms latency)
        self._paint(self._active_bg)

    def _on_release(self, ev) -> None:
        was_pressed = self._pressed
        self._pressed = False
        inside = 0 <= ev.x <= self.winfo_width() and 0 <= ev.y <= self.winfo_height()
        self._hovered = inside
        # Ensure active press state is briefly perceptible and eases cleanly back
        self._paint(self._active_bg)
        self._transition_to(self._hover_bg if inside else self._bg, BTN_PRESS_MS)
        if was_pressed and inside:
            self._command()


class CheckToggle(tk.Frame):
    """Anti-aliased rounded checkbox + smooth sans-serif label toggle with
    tactile press/hover transitions."""

    def __init__(
        self,
        master: tk.Misc,
        text: str,
        command,
        *,
        icons: IconCache,
        palette: ThemePalette,
        anims: AnimationController | None = None,
        font=("Segoe UI", 9),
        bg: str | None = None,
    ) -> None:
        base_bg = bg or palette.canvas
        super().__init__(
            master,
            bg=base_bg,
            padx=8,
            pady=3,
            cursor="hand2",
            highlightthickness=1,
            highlightbackground=palette.border,
            highlightcolor=palette.border,
        )
        self._command = command
        self._icons = icons
        self._p = palette
        self._anims = anims
        self._anim_key = f"chk:{id(self)}"
        self._base_bg = base_bg
        self._rendered_bg = base_bg
        self._checked = False
        self._hovered = False
        self._pressed = False

        self._icon_lbl = tk.Label(self, bg=base_bg, bd=0, cursor="hand2")
        self._icon_lbl.pack(side="left", padx=(0, 6))
        self._lbl = tk.Label(
            self, text=text, font=font, fg=palette.text_secondary, bg=base_bg, cursor="hand2"
        )
        self._lbl.pack(side="left")

        for w in (self, self._icon_lbl, self._lbl):
            w.bind("<Enter>", self._on_enter)
            w.bind("<Leave>", self._on_leave)
            w.bind("<ButtonPress-1>", self._on_press)
            w.bind("<ButtonRelease-1>", self._on_release)

        self._paint(base_bg)

    def set_checked(self, checked: bool) -> None:
        if checked != self._checked:
            self._checked = checked
            self._paint(self._rendered_bg)

    def _paint(self, cur_bg: str) -> None:
        p = self._p
        self._rendered_bg = cur_bg
        bd = p.accent if self._checked else p.border
        self.configure(bg=cur_bg, highlightbackground=bd, highlightcolor=bd)
        self._lbl.configure(
            bg=cur_bg, fg=p.text_primary if self._checked else p.text_secondary
        )
        if self._checked:
            img = self._icons.get("checkbox_on", 14, p.accent, cur_bg)
        else:
            img = self._icons.get(
                "checkbox_off", 14, p.text_muted, cur_bg, fill_hex=p.elevated
            )
        self._icon_lbl.configure(bg=cur_bg, image=img)
        self._icon_lbl.image = img  # type: ignore[attr-defined]

    def _fade_bg(self, dest_bg: str, duration_ms: float) -> None:
        start_bg = self._rendered_bg
        if self._anims is None or start_bg == dest_bg:
            if self._anims is not None:
                self._anims.cancel(self._anim_key)
            self._paint(dest_bg)
            return
        self._anims.start(
            self._anim_key,
            duration_ms,
            lambda t: self._paint(lerp_hex(start_bg, dest_bg, t)),
        )

    def _on_enter(self, _ev=None) -> None:
        self._hovered = True
        if not self._pressed:
            self._fade_bg(self._p.hover, BTN_HOVER_MS)

    def _on_leave(self, _ev=None) -> None:
        self._hovered = False
        self._pressed = False
        self._fade_bg(self._base_bg, BTN_HOVER_MS)

    def _on_press(self, _ev=None) -> None:
        self._pressed = True
        if self._anims is not None:
            self._anims.cancel(self._anim_key)
        self._paint(self._p.active)

    def _on_release(self, _ev=None) -> None:
        was_pressed = self._pressed
        self._pressed = False
        self._paint(self._p.active)
        self._fade_bg(self._p.hover if self._hovered else self._base_bg, BTN_PRESS_MS)
        if was_pressed:
            self._command()


class ChevronToggle(tk.Frame):
    """Clean ghost ``Details`` button whose anti-aliased chevron rotates smoothly
    during drawer expand/collapse transitions."""

    def __init__(
        self,
        master: tk.Misc,
        text: str,
        command,
        *,
        icons: IconCache,
        palette: ThemePalette,
        anims: AnimationController | None = None,
        font=("Segoe UI", 9),
    ) -> None:
        super().__init__(master, bg=palette.canvas, padx=8, pady=4, cursor="hand2")
        self._command = command
        self._icons = icons
        self._p = palette
        self._anims = anims
        self._anim_key = f"chv:{id(self)}"
        self._progress = 0.0  # 0.0 = collapsed (0 deg), 1.0 = expanded (180 deg)
        self._hovered = False
        self._pressed = False
        self._rendered_bg = palette.canvas

        self._lbl = tk.Label(
            self, text=text, font=font, fg=palette.text_secondary, bg=palette.canvas, cursor="hand2"
        )
        self._lbl.pack(side="left", padx=(0, 4))
        self._icon_lbl = tk.Label(self, bg=palette.canvas, bd=0, cursor="hand2")
        self._icon_lbl.pack(side="left")

        for w in (self, self._lbl, self._icon_lbl):
            w.bind("<Enter>", self._on_enter)
            w.bind("<Leave>", self._on_leave)
            w.bind("<ButtonPress-1>", self._on_press)
            w.bind("<ButtonRelease-1>", self._on_release)

        self._paint()

    def set_expanded(self, expanded: bool) -> None:
        self.set_progress(1.0 if expanded else 0.0)

    def set_progress(self, frac: float) -> None:
        clamped = max(0.0, min(1.0, float(frac)))
        if abs(clamped - self._progress) < 0.01 and clamped not in (0.0, 1.0):
            return
        self._progress = clamped
        self._paint()

    def _resting_bg(self) -> str:
        p = self._p
        if self._hovered or self._progress > 0.05:
            return p.hover
        return p.canvas

    def _paint(self, bg_override: str | None = None) -> None:
        p = self._p
        bg = bg_override if bg_override is not None else self._resting_bg()
        self._rendered_bg = bg
        active_look = self._hovered or self._pressed or self._progress > 0.05
        fg = p.text_primary if active_look else p.text_secondary
        self.configure(bg=bg)
        self._lbl.configure(bg=bg, fg=fg)
        # Quantize angle into 30-degree steps (7 cached frames total: 0..180)
        deg = int(round((self._progress * 180.0) / 30.0)) * 30
        if deg <= 0:
            kind = "chevron_down"
        elif deg >= 180:
            kind = "chevron_up"
        else:
            kind = f"chevron_deg_{deg}"
        img = self._icons.get(kind, 12, fg, bg)
        self._icon_lbl.configure(bg=bg, image=img)
        self._icon_lbl.image = img  # type: ignore[attr-defined]

    def _fade_bg(self, dest_bg: str, duration_ms: float) -> None:
        start_bg = self._rendered_bg
        if self._anims is None or start_bg == dest_bg:
            if self._anims is not None:
                self._anims.cancel(self._anim_key)
            self._paint(dest_bg)
            return
        self._anims.start(
            self._anim_key,
            duration_ms,
            lambda t: self._paint(lerp_hex(start_bg, dest_bg, t)),
        )

    def _on_enter(self, _ev=None) -> None:
        self._hovered = True
        if not self._pressed:
            self._fade_bg(self._p.hover, BTN_HOVER_MS)

    def _on_leave(self, _ev=None) -> None:
        self._hovered = False
        self._pressed = False
        self._fade_bg(self._resting_bg(), BTN_HOVER_MS)

    def _on_press(self, _ev=None) -> None:
        self._pressed = True
        if self._anims is not None:
            self._anims.cancel(self._anim_key)
        self._paint(self._p.active)

    def _on_release(self, _ev=None) -> None:
        was_pressed = self._pressed
        self._pressed = False
        if was_pressed:
            self._command()
        self._fade_bg(self._resting_bg(), BTN_PRESS_MS)


class TrackerApp:
    def __init__(
        self,
        tracker: Tracker,
        paths: AppPaths,
        use_hooks: bool = True,
        start_in_test_mode: bool = False,
        anim_clock: ClockFn | None = None,
    ) -> None:
        enable_windows_high_dpi()
        self._live_tracker = tracker
        self._test_tracker: Tracker | None = None
        self._test_storage: Storage | None = None
        self.test_mode = False
        self.paths = paths
        self.queue: "queue.Queue[HookEvent]" = queue.Queue(maxsize=MAX_HOOK_QUEUE)

        s = tracker.settings
        self.palette: ThemePalette = get_palette(s.theme)
        self.detector = ForegroundDetector(s.window_title_patterns, s.process_names)
        self.hooks: InputHookThread | None = None
        self.focus_snap: FocusSnapshot = UNFOCUSED_SNAPSHOT

        self.details_open = False
        self._drawer_open_frac = 0.0
        self.active_tab = TAB_SESSION
        self.reset_armed = False
        self._reset_arm_after_id: str | None = None
        self._ui_cache: dict[str, object] = {}
        self._target_work_ratio = 0.0
        self._displayed_work_ratio = 0.0

        self.root = tk.Tk()
        self.root.title("Ginger Tracker")
        ico = resource_path("assets/ginger_tracker.ico")
        if ico.exists():
            try:
                self.root.iconbitmap(default=str(ico))
            except tk.TclError:
                pass
        self.typo: Typography = resolve_typography(self.root)
        self.icons = IconCache(get_dpi_scale(self.root))
        self.anims = (
            AnimationController(self.root, clock=anim_clock)
            if anim_clock is not None
            else AnimationController(self.root)
        )
        self.root.configure(bg=self.palette.canvas)
        self.root.resizable(False, False)
        self.topmost_var = tk.BooleanVar(value=True)
        self.root.attributes("-topmost", True)
        self.root.protocol("WM_DELETE_WINDOW", self.on_close)

        self.sandbox = SandboxWindowManager(
            self.root, self.detector.sandbox_hwnds, on_change=self.detector.invalidate_cache
        )

        # Persistent StringVars (survive live Dark <-> Light rebuilds cleanly)
        self.timer_var = tk.StringVar(value="00:00:00")
        self.maps_var = tk.StringVar(value="0")
        self.pace_num_var = tk.StringVar(value="--")
        self.pace_var = tk.StringVar(value="--/hr")
        self.work_goal_nums_var = tk.StringVar(value="00:00:00 / 06:00:00")
        self.work_goal_pct_var = tk.StringVar(value="(0.0%)")
        self.work_goal_left_var = tk.StringVar(value="00:00:00 / 06:00:00  (0.0%)")
        self.work_goal_right_var = tk.StringVar(value="06:00:00 remaining")
        self.feedback_var = tk.StringVar(value="")
        self.windows_var = tk.StringVar(value="ginger-2025.exe · 0 windows")
        self.filter_test_var = tk.StringVar(value="")
        self.test_event_var = tk.StringVar(value="Test Mode active (shift DB untouched)")

        self.d_vars: dict[str, tk.StringVar] = {
            k: tk.StringVar(value="--")
            for k in (
                "active",
                "active_sub",
                "idle_unfocused",
                "paused_sub",
                "cycle",
                "cycle_sub",
                "topo",
                "topo_sub",
                "idle",
                "unfocused",
                "paused",
                "maps_detail",
                "rate",
            )
        }

        self.target_hours_var = tk.StringVar(value=_fmt_num(s.target_hours))
        self.proc_filter_var = tk.StringVar(value=", ".join(s.process_names))
        self.title_filter_var = tk.StringVar(value=", ".join(s.window_title_patterns))
        self.idle_entry_var = tk.StringVar(value=_fmt_num(s.idle_timeout_s / 60.0))
        self.autodl_delay_var = tk.StringVar(value=_fmt_num(s.auto_download_delay_s))

        self._live_tracker.notify = self._set_status
        self.shell: tk.Frame | None = None

        self._build_ui()
        apply_window_chrome_theme(self.root, self.palette)

        if use_hooks:
            self.hooks = InputHookThread(self.queue).start_and_wait()
            if self.hooks.error:
                self._set_status(f"Hooks unavailable: {self.hooks.error}")

        if start_in_test_mode:
            self.details_open = True
            self._drawer_open_frac = 1.0
            self.active_tab = TAB_PREFERENCES
            self.set_test_mode(True)
            self._apply_drawer_state_instant()

    @property
    def tracker(self) -> Tracker:
        return (
            self._test_tracker
            if (self.test_mode and self._test_tracker is not None)
            else self._live_tracker
        )

    # ------------------------------------------------------------------
    # UI Construction (flush native canvas, locked width, zero reflow jitter)
    # ------------------------------------------------------------------
    def _build_ui(self) -> None:
        p = self.palette
        self.anims.cancel_all()
        if self.shell is not None:
            self.shell.destroy()
        self.icons.clear()
        self.root.configure(bg=p.canvas)

        self.shell = tk.Frame(self.root, bg=p.canvas, bd=0, highlightthickness=0)
        self.shell.pack(fill="both", expand=True)

        self.main_bar = self._build_main_bar(self.shell)
        self._build_drawer(self.shell)
        self._install_width_strut(self.shell)
        self._apply_drawer_state_instant()

    def _install_width_strut(self, parent: tk.Frame) -> None:
        """Keep a steady horizontal window width across collapsed bar,
        Session tab, and Preferences tab so transitions never shift width."""
        self.root.update_idletasks()
        w_bar = self.main_bar.winfo_reqwidth()
        w_sess = self.session_pane.winfo_reqwidth() + 2 * SPACE_12
        w_pref = self.prefs_pane.winfo_reqwidth() + 2 * SPACE_12
        steady_w = max(w_bar, w_sess, w_pref)
        tk.Frame(parent, width=steady_w, height=0, bg=self.palette.canvas).pack(fill="x")

    def _build_main_bar(self, parent: tk.Frame) -> tk.Frame:
        """Toggl / Linear style compact mini-bar (52 px inner height, 8/12 px grid)."""
        p, ty = self.palette, self.typo

        bar = tk.Frame(parent, bg=p.canvas, padx=SPACE_12, pady=10)
        bar.pack(fill="x")

        # ---- Left: Anti-aliased status dot + sans-serif status + tabular timer ----
        left = tk.Frame(bar, bg=p.canvas)
        left.pack(side="left")

        self.status_dot = StatusDot(left, icons=self.icons, bg=p.canvas)
        self.status_dot.pack(side="left", padx=(0, 6))

        st0 = p.status[TimerState.UNFOCUSED]
        self.status_lbl = tk.Label(
            left,
            text=st0.label,
            font=ty.status_text,
            fg=p.text_secondary,
            bg=p.canvas,
            width=9,
            anchor="w",
        )
        self.status_lbl.pack(side="left", padx=(0, SPACE_8))

        self.timer_lbl = tk.Label(
            left,
            textvariable=self.timer_var,
            font=ty.timer_hero,
            fg=p.text_primary,
            bg=p.canvas,
        )
        self.timer_lbl.pack(side="left")

        # 1 px vertical hairline divider
        tk.Frame(bar, bg=p.border, width=1, height=18).pack(
            side="left", padx=SPACE_12
        )

        # ---- Center: Tabular digits paired with smooth sans-serif unit labels ----
        center = tk.Frame(bar, bg=p.canvas)
        center.pack(side="left")

        tk.Label(
            center,
            textvariable=self.maps_var,
            font=ty.num_inline,
            fg=p.text_primary,
            bg=p.canvas,
        ).pack(side="left")
        tk.Label(
            center,
            text=" maps  ·  ",
            font=ty.ui,
            fg=p.text_secondary,
            bg=p.canvas,
        ).pack(side="left")
        tk.Label(
            center,
            textvariable=self.pace_num_var,
            font=ty.num_inline,
            fg=p.text_secondary,
            bg=p.canvas,
        ).pack(side="left")
        tk.Label(
            center,
            text="/hr",
            font=ty.ui,
            fg=p.text_secondary,
            bg=p.canvas,
        ).pack(side="left")

        # 1 px vertical hairline divider before controls
        tk.Frame(bar, bg=p.border, width=1, height=18).pack(
            side="left", padx=SPACE_12
        )

        # ---- Right: Anti-aliased icon+text controls with tactile feedback ----
        right = tk.Frame(bar, bg=p.canvas)
        right.pack(side="right")

        self.undo_btn = GhostButton(
            right,
            "Undo",
            self._guard(self._undo),
            bg=p.canvas,
            fg=p.text_secondary,
            hover_bg=p.hover,
            active_bg=p.active,
            border=p.border,
            icons=self.icons,
            icon_kind="undo",
            icon_px=13,
            anims=self.anims,
            padx=9,
            pady=3,
            font=ty.ui,
        )
        self.undo_btn.pack(side="left", padx=(0, SPACE_8))

        self.pause_btn = GhostButton(
            right,
            "Pause",
            self._guard(self._toggle_pause),
            bg=p.canvas,
            fg=p.text_secondary,
            hover_bg=p.hover,
            active_bg=p.active,
            border=p.border,
            icons=self.icons,
            icon_kind="pause",
            icon_px=13,
            anims=self.anims,
            padx=9,
            pady=3,
            font=ty.ui,
        )
        self.pause_btn.pack(side="left", padx=(0, SPACE_8))

        self.autodl_toggle = CheckToggle(
            right,
            "Auto-DL",
            self._guard(self._toggle_autodl),
            icons=self.icons,
            palette=p,
            anims=self.anims,
            font=ty.ui,
            bg=p.canvas,
        )
        self.autodl_toggle.pack(side="left", padx=(0, SPACE_8))

        self.details_toggle = ChevronToggle(
            right,
            "Details",
            self._toggle_details,
            icons=self.icons,
            palette=p,
            anims=self.anims,
            font=ty.ui,
        )
        self.details_toggle.pack(side="left")

        # ---- Bottom 2 px progress hairline for Target Worktime Hours ----
        self.front_progress = tk.Canvas(
            parent, height=2, bg=p.track_bg, highlightthickness=0, bd=0
        )
        self.front_progress.pack(fill="x")
        self.front_progress_fill = self.front_progress.create_rectangle(
            0, 0, 0, 2, fill=p.accent, width=0
        )
        self.front_progress.bind("<Configure>", lambda _e: self._redraw_progress_line())
        return bar

    def _build_drawer(self, parent: tk.Frame) -> None:
        p, ty = self.palette, self.typo
        # Viewport clipper enables smooth slide-reveal without squishing children
        self.drawer_viewport = tk.Frame(parent, bg=p.canvas, bd=0, highlightthickness=0)
        self.drawer = tk.Frame(self.drawer_viewport, bg=p.canvas)

        # Header row: Segmented Tab Switcher (Session | Preferences) + quiet feedback
        hdr = tk.Frame(self.drawer, bg=p.canvas, padx=SPACE_12, pady=10)
        hdr.pack(fill="x")

        seg = tk.Frame(
            hdr,
            bg=p.canvas,
            highlightthickness=1,
            highlightbackground=p.border,
            padx=2,
            pady=2,
        )
        seg.pack(side="left")

        self.tab_session_btn = GhostButton(
            seg,
            "Session",
            lambda: self._switch_tab(TAB_SESSION),
            bg=p.elevated,
            fg=p.text_primary,
            hover_bg=p.hover,
            active_bg=p.active,
            border=None,
            anims=self.anims,
            padx=SPACE_12,
            pady=3,
            font=ty.ui_medium,
        )
        self.tab_session_btn.pack(side="left", padx=(0, 2))

        self.tab_prefs_btn = GhostButton(
            seg,
            "Preferences",
            lambda: self._switch_tab(TAB_PREFERENCES),
            bg=p.canvas,
            fg=p.text_secondary,
            hover_bg=p.hover,
            active_bg=p.active,
            border=None,
            anims=self.anims,
            padx=SPACE_12,
            pady=3,
            font=ty.ui_medium,
        )
        self.tab_prefs_btn.pack(side="left")

        tk.Label(
            hdr,
            textvariable=self.feedback_var,
            font=ty.caption_small,
            fg=p.text_secondary,
            bg=p.canvas,
            anchor="e",
        ).pack(side="right", fill="x", expand=True, padx=(SPACE_12, 0))

        self.tab_host = tk.Frame(self.drawer, bg=p.canvas)
        self.tab_host.pack(fill="both", expand=True, padx=SPACE_12, pady=(0, SPACE_12))

        self.session_pane = self._build_session_tab(self.tab_host)
        self.prefs_pane = self._build_preferences_tab(self.tab_host)
        self._apply_active_tab_instant()

    def _build_session_tab(self, parent: tk.Frame) -> tk.Frame:
        """Session Tab: Worktime target row, 2x2 hairline stat grid, and subtle actions."""
        p, ty = self.palette, self.typo
        pane = tk.Frame(parent, bg=p.canvas)

        goal_row = tk.Frame(pane, bg=p.canvas)
        goal_row.pack(fill="x", pady=(0, SPACE_8))
        tk.Label(
            goal_row, text="Worktime Goal", font=ty.caption, fg=p.text_secondary, bg=p.canvas
        ).pack(side="left", padx=(0, SPACE_8))
        tk.Label(
            goal_row,
            textvariable=self.work_goal_nums_var,
            font=ty.num_regular,
            fg=p.text_primary,
            bg=p.canvas,
        ).pack(side="left")
        tk.Label(
            goal_row,
            textvariable=self.work_goal_pct_var,
            font=ty.caption,
            fg=p.text_secondary,
            bg=p.canvas,
        ).pack(side="left", padx=(6, 0))
        tk.Label(
            goal_row,
            textvariable=self.work_goal_right_var,
            font=ty.caption,
            fg=p.text_secondary,
            bg=p.canvas,
        ).pack(side="right")

        grid_outer = tk.Frame(
            pane, bg=p.border, highlightthickness=1, highlightbackground=p.border
        )
        grid_outer.pack(fill="x")
        grid_outer.grid_columnconfigure(0, weight=1, uniform="stat_col")
        grid_outer.grid_columnconfigure(2, weight=1, uniform="stat_col")

        cells = [
            (0, 0, "Active Time", "active", "active_sub"),
            (0, 2, "Idle / Unfocused", "idle_unfocused", "paused_sub"),
            (2, 0, "Avg Cycle", "cycle", "cycle_sub"),
            (2, 2, "Topology %", "topo", "topo_sub"),
        ]
        for r, c, title, val_key, sub_key in cells:
            cell = tk.Frame(grid_outer, bg=p.elevated, padx=SPACE_12, pady=10)
            cell.grid(row=r, column=c, sticky="nsew")
            tk.Label(
                cell, text=title, font=ty.caption, fg=p.text_secondary, bg=p.elevated
            ).pack(anchor="w")
            tk.Label(
                cell,
                textvariable=self.d_vars[val_key],
                font=ty.stat_value,
                fg=p.text_primary,
                bg=p.elevated,
            ).pack(anchor="w", pady=(2, 1))
            tk.Label(
                cell,
                textvariable=self.d_vars[sub_key],
                font=ty.caption_small,
                fg=p.text_muted,
                bg=p.elevated,
            ).pack(anchor="w")

        tk.Frame(grid_outer, bg=p.border, width=1).grid(row=0, column=1, rowspan=3, sticky="ns")
        tk.Frame(grid_outer, bg=p.border, height=1).grid(row=1, column=0, columnspan=3, sticky="ew")

        tk.Label(
            pane,
            textvariable=self.windows_var,
            font=ty.caption_small,
            fg=p.text_muted,
            bg=p.canvas,
            anchor="w",
        ).pack(fill="x", pady=(SPACE_8, SPACE_8))

        actions = tk.Frame(pane, bg=p.canvas)
        actions.pack(fill="x")

        self.rework_btn = GhostButton(
            actions,
            "Flag Last as Rework",
            self._guard(self._rework),
            bg=p.elevated,
            fg=p.text_primary,
            hover_bg=p.hover,
            active_bg=p.active,
            border=p.border,
            icons=self.icons,
            icon_kind="rework",
            icon_px=13,
            anims=self.anims,
            padx=10,
            pady=4,
            font=ty.ui,
        )
        self.rework_btn.pack(side="left", padx=(0, SPACE_8))

        GhostButton(
            actions,
            "Copy Summary",
            self._guard(self._copy_shift_summary),
            bg=p.elevated,
            fg=p.text_primary,
            hover_bg=p.hover,
            active_bg=p.active,
            border=p.border,
            icons=self.icons,
            icon_kind="copy",
            icon_px=13,
            anims=self.anims,
            padx=10,
            pady=4,
            font=ty.ui,
        ).pack(side="left", padx=(0, SPACE_8))

        GhostButton(
            actions,
            "Export CSV",
            self._guard(self._export),
            bg=p.elevated,
            fg=p.text_primary,
            hover_bg=p.hover,
            active_bg=p.active,
            border=p.border,
            icons=self.icons,
            icon_kind="export",
            icon_px=13,
            anims=self.anims,
            padx=10,
            pady=4,
            font=ty.ui,
        ).pack(side="left")

        self.reset_host = tk.Frame(actions, bg=p.canvas)
        self.reset_host.pack(side="right")
        self._render_reset_controls()

        return pane

    def _render_reset_controls(self) -> None:
        p, ty = self.palette, self.typo
        for child in self.reset_host.winfo_children():
            child.destroy()
        if not self.reset_armed:
            GhostButton(
                self.reset_host,
                "Reset Session",
                self._arm_reset_shift,
                bg=p.canvas,
                fg=p.danger_text,
                hover_bg=p.danger_hover_bg,
                active_bg=p.danger_hover_bg,
                border=None,
                anims=self.anims,
                padx=8,
                pady=4,
                font=ty.ui,
            ).pack(side="right")
        else:
            GhostButton(
                self.reset_host,
                "Cancel",
                self._disarm_reset_shift,
                bg=p.canvas,
                fg=p.text_secondary,
                hover_bg=p.hover,
                active_bg=p.active,
                border=p.border,
                anims=self.anims,
                padx=8,
                pady=3,
                font=ty.ui,
            ).pack(side="right")
            GhostButton(
                self.reset_host,
                "Confirm Reset",
                self._guard(self._confirm_reset_shift),
                bg=p.danger_hover_bg,
                fg=p.danger_text,
                hover_bg=p.hover,
                active_bg=p.active,
                border=p.danger_text,
                anims=self.anims,
                padx=10,
                pady=3,
                font=ty.ui_medium,
            ).pack(side="right", padx=(0, 6))

    def _build_preferences_tab(self, parent: tk.Frame) -> tk.Frame:
        """Preferences Tab: Clean form rows with right-aligned controls."""
        p, ty = self.palette, self.typo
        pane = tk.Frame(parent, bg=p.canvas)

        form = tk.Frame(
            pane, bg=p.elevated, highlightthickness=1, highlightbackground=p.border
        )
        form.pack(fill="x")

        def _form_row(add_divider: bool = True) -> tk.Frame:
            r = tk.Frame(form, bg=p.elevated, padx=SPACE_12, pady=7)
            r.pack(fill="x")
            if add_divider:
                tk.Frame(form, bg=p.border, height=1).pack(fill="x")
            return r

        # Row 1: Theme (Dark / Light segmented toggle) + Pin on Top
        r1 = _form_row(add_divider=True)
        tk.Label(r1, text="Theme", font=ty.ui, fg=p.text_primary, bg=p.elevated).pack(
            side="left"
        )

        r1_right = tk.Frame(r1, bg=p.elevated)
        r1_right.pack(side="right")

        self.pin_toggle = CheckToggle(
            r1_right,
            "Pin on Top",
            self._toggle_topmost,
            icons=self.icons,
            palette=p,
            anims=self.anims,
            font=ty.ui,
            bg=p.elevated,
        )
        self.pin_toggle.set_checked(self.topmost_var.get())
        self.pin_toggle.pack(side="right", padx=(SPACE_8, 0))

        t_seg = tk.Frame(
            r1_right,
            bg=p.canvas,
            highlightthickness=1,
            highlightbackground=p.border,
            padx=2,
            pady=2,
        )
        t_seg.pack(side="right")

        is_dark = p.is_dark
        GhostButton(
            t_seg,
            "Dark",
            lambda: self.set_theme("dark"),
            bg=p.elevated if is_dark else p.canvas,
            fg=p.text_primary if is_dark else p.text_secondary,
            hover_bg=p.hover,
            active_bg=p.active,
            anims=self.anims,
            padx=10,
            pady=2,
            font=ty.ui_medium if is_dark else ty.ui,
        ).pack(side="left", padx=(0, 2))
        GhostButton(
            t_seg,
            "Light",
            lambda: self.set_theme("light"),
            bg=p.elevated if not is_dark else p.canvas,
            fg=p.text_primary if not is_dark else p.text_secondary,
            hover_bg=p.hover,
            active_bg=p.active,
            anims=self.anims,
            padx=10,
            pady=2,
            font=ty.ui_medium if not is_dark else ty.ui,
        ).pack(side="left")

        # Row 2: Target Process (default ginger-2025.exe) + Title Override + Test
        r2 = _form_row(add_divider=True)
        tk.Label(
            r2, text="Target Process", font=ty.ui, fg=p.text_primary, bg=p.elevated
        ).pack(side="left")

        r2_right = tk.Frame(r2, bg=p.elevated)
        r2_right.pack(side="right")
        GhostButton(
            r2_right,
            "Test",
            self._test_window_filter,
            bg=p.canvas,
            fg=p.text_secondary,
            hover_bg=p.hover,
            active_bg=p.active,
            border=p.border,
            anims=self.anims,
            padx=8,
            pady=2,
            font=ty.ui,
        ).pack(side="right")
        e_title = self._themed_entry(r2_right, self.title_filter_var, width=12, numeric=False)
        e_title.pack(side="right", padx=(5, 6))
        e_title.bind("<Return>", lambda _e: self._guard(self._save_preferences)())
        tk.Label(
            r2_right, text="Title", font=ty.caption_small, fg=p.text_muted, bg=p.elevated
        ).pack(side="right")
        e_proc = self._themed_entry(r2_right, self.proc_filter_var, width=17, numeric=False)
        e_proc.pack(side="right", padx=(0, SPACE_8))
        e_proc.bind("<Return>", lambda _e: self._guard(self._save_preferences)())

        # Row 3: Daily Target Hours (decimal hours, 0 = disabled)
        r3 = _form_row(add_divider=True)
        tk.Label(
            r3, text="Daily Target Hours", font=ty.ui, fg=p.text_primary, bg=p.elevated
        ).pack(side="left")
        r3_right = tk.Frame(r3, bg=p.elevated)
        r3_right.pack(side="right")
        tk.Label(
            r3_right, text="hrs (0 = off)", font=ty.caption_small, fg=p.text_muted, bg=p.elevated
        ).pack(side="right", padx=(6, 0))
        e_hours = self._themed_entry(r3_right, self.target_hours_var, width=7, numeric=True)
        e_hours.pack(side="right")
        e_hours.bind("<Return>", lambda _e: self._guard(self._save_preferences)())

        # Row 4: Idle Timeout (mins) & Auto-DL Delay (secs)
        r4 = _form_row(add_divider=False)
        tk.Label(
            r4, text="Timers", font=ty.ui, fg=p.text_primary, bg=p.elevated
        ).pack(side="left")
        r4_right = tk.Frame(r4, bg=p.elevated)
        r4_right.pack(side="right")

        e_delay = self._themed_entry(r4_right, self.autodl_delay_var, width=5, numeric=True)
        e_delay.pack(side="right")
        e_delay.bind("<Return>", lambda _e: self._guard(self._save_preferences)())
        tk.Label(
            r4_right, text="Auto-DL (s)", font=ty.caption_small, fg=p.text_secondary, bg=p.elevated
        ).pack(side="right", padx=(SPACE_12, 6))

        e_idle = self._themed_entry(r4_right, self.idle_entry_var, width=5, numeric=True)
        e_idle.pack(side="right")
        e_idle.bind("<Return>", lambda _e: self._guard(self._save_preferences)())
        tk.Label(
            r4_right, text="Idle (min)", font=ty.caption_small, fg=p.text_secondary, bg=p.elevated
        ).pack(side="right", padx=(0, 6))

        self.filter_test_lbl = tk.Label(
            pane,
            textvariable=self.filter_test_var,
            font=ty.caption_small,
            fg=p.text_secondary,
            bg=p.canvas,
            anchor="w",
        )
        if self.filter_test_var.get():
            self.filter_test_lbl.pack(fill="x", pady=(6, 0))

        self.test_strip = tk.Frame(
            pane,
            bg=p.elevated,
            padx=10,
            pady=5,
            highlightthickness=1,
            highlightbackground=p.border,
        )
        tk.Label(
            self.test_strip,
            textvariable=self.test_event_var,
            font=ty.caption_small,
            fg=p.text_secondary,
            bg=p.elevated,
            anchor="w",
        ).pack(side="left", fill="x", expand=True)
        GhostButton(
            self.test_strip,
            "+ Mock Window",
            self._spawn_mock_window,
            bg=p.canvas,
            fg=p.text_primary,
            hover_bg=p.hover,
            active_bg=p.active,
            border=p.border,
            anims=self.anims,
            padx=8,
            pady=2,
            font=ty.caption_small,
        ).pack(side="right", padx=(SPACE_8, 0))
        if self.test_mode:
            self.test_strip.pack(fill="x", pady=(SPACE_8, 0))

        footer = tk.Frame(pane, bg=p.canvas)
        footer.pack(fill="x", pady=(10, 0))

        self.test_mode_toggle = CheckToggle(
            footer,
            "Test Mode",
            self._guard(lambda: self.set_test_mode(not self.test_mode)),
            icons=self.icons,
            palette=p,
            anims=self.anims,
            font=ty.ui,
            bg=p.canvas,
        )
        self.test_mode_toggle.set_checked(self.test_mode)
        self.test_mode_toggle.pack(side="left", padx=(0, SPACE_8))

        GhostButton(
            footer,
            "+1",
            self._guard(lambda: self.tracker.adjust(1)),
            bg=p.elevated,
            fg=p.text_secondary,
            hover_bg=p.hover,
            active_bg=p.active,
            border=p.border,
            anims=self.anims,
            padx=8,
            pady=3,
            font=ty.ui,
        ).pack(side="left", padx=(0, 4))

        GhostButton(
            footer,
            "-1",
            self._guard(lambda: self.tracker.adjust(-1)),
            bg=p.elevated,
            fg=p.text_secondary,
            hover_bg=p.hover,
            active_bg=p.active,
            border=p.border,
            anims=self.anims,
            padx=8,
            pady=3,
            font=ty.ui,
        ).pack(side="left")

        GhostButton(
            footer,
            "Save Preferences",
            self._guard(self._save_preferences),
            bg=p.elevated,
            fg=p.text_primary,
            hover_bg=p.hover,
            active_bg=p.active,
            border=p.accent,
            icons=self.icons,
            icon_kind="check",
            icon_px=13,
            anims=self.anims,
            padx=SPACE_12,
            pady=4,
            font=ty.ui_medium,
        ).pack(side="right")

        return pane

    def _themed_entry(
        self, parent: tk.Misc, var: tk.StringVar, width: int, *, numeric: bool = True
    ) -> tk.Entry:
        """Use tabular monospace for numeric fields and clean sans-serif for text fields."""
        p = self.palette
        return tk.Entry(
            parent,
            textvariable=var,
            width=width,
            bg=p.canvas,
            fg=p.text_primary,
            insertbackground=p.text_primary,
            justify="right" if numeric else "left",
            relief="flat",
            bd=3,
            font=self.typo.entry_mono if numeric else self.typo.entry_sans,
            highlightthickness=1,
            highlightbackground=p.border,
            highlightcolor=p.accent,
        )

    def _redraw_progress_line(self) -> None:
        w_front = max(1, self.front_progress.winfo_width())
        fill_w = int(round(w_front * self._displayed_work_ratio))
        self.front_progress.coords(self.front_progress_fill, 0, 0, fill_w, 2)

    def _animate_progress_line(self, new_ratio: float) -> None:
        self._target_work_ratio = new_ratio
        start_r = self._displayed_work_ratio
        if abs(new_ratio - start_r) < 0.004:
            self.anims.cancel("progress")
            self._displayed_work_ratio = new_ratio
            self._redraw_progress_line()
            return

        def _step(t: float) -> None:
            self._displayed_work_ratio = start_r + (new_ratio - start_r) * t
            self._redraw_progress_line()

        self.anims.start("progress", PROGRESS_ANIM_MS, _step)

    # ------------------------------------------------------------------
    # Smooth Theme, Drawer & Tab Transitions
    # ------------------------------------------------------------------
    def set_theme(self, theme_name: str) -> None:
        new_palette = get_palette(theme_name)
        if (
            new_palette.name == self.palette.name
            and self._live_tracker.settings.theme == new_palette.name
        ):
            return
        self.palette = new_palette
        updated = replace(self._live_tracker.settings, theme=new_palette.name)
        self._live_tracker.update_settings(updated)
        if self._test_tracker is not None:
            self._test_tracker.update_settings(replace(updated))
        self._ui_cache.clear()
        self._build_ui()
        apply_window_chrome_theme(self.root, self.palette)
        self._set_status(f"{new_palette.name.capitalize()} theme saved")
        self.refresh(schedule=False)

    def _apply_active_tab_instant(self) -> None:
        p = self.palette
        self.anims.cancel("tab")
        self.session_pane.place_forget()
        self.prefs_pane.place_forget()
        self.tab_host.pack_propagate(True)
        if self.active_tab == TAB_SESSION:
            self.prefs_pane.pack_forget()
            self.session_pane.pack(fill="both", expand=True)
            self.tab_session_btn.set_style(p.elevated, p.text_primary, p.hover, p.active)
            self.tab_prefs_btn.set_style(p.canvas, p.text_secondary, p.hover, p.active)
        else:
            self.session_pane.pack_forget()
            self.prefs_pane.pack(fill="both", expand=True)
            self.tab_prefs_btn.set_style(p.elevated, p.text_primary, p.hover, p.active)
            self.tab_session_btn.set_style(p.canvas, p.text_secondary, p.hover, p.active)

    def _switch_tab(self, tab: str, *, animate: bool = True) -> None:
        if tab == self.active_tab:
            return
        prev_tab = self.active_tab
        self.active_tab = tab
        if self.reset_armed:
            self._disarm_reset_shift()
        self.refresh(schedule=False)

        if not animate or not self.details_open:
            self._apply_active_tab_instant()
            return

        # If drawer expand/collapse is mid-flight, settle it cleanly first
        if self.anims.is_active("drawer"):
            self.anims.cancel("drawer")
            self._apply_drawer_state_instant()

        p = self.palette
        old_pane = self.session_pane if prev_tab == TAB_SESSION else self.prefs_pane
        new_pane = self.session_pane if tab == TAB_SESSION else self.prefs_pane

        self.root.update_idletasks()
        old_h = max(1, self.tab_host.winfo_height() or old_pane.winfo_reqheight())

        # Unmap old pane and measure new pane cleanly at full width without squishing
        old_pane.pack_forget()
        old_pane.place_forget()
        new_pane.pack_forget()
        new_pane.place_forget()
        new_h = max(1, new_pane.winfo_reqheight())

        # Smooth segmented-button background glide
        if tab == TAB_SESSION:
            self.tab_session_btn.set_style(
                p.elevated, p.text_primary, p.hover, p.active, animate=True, duration_ms=TAB_ANIM_MS
            )
            self.tab_prefs_btn.set_style(
                p.canvas, p.text_secondary, p.hover, p.active, animate=True, duration_ms=TAB_ANIM_MS
            )
            slide_start = -6
        else:
            self.tab_prefs_btn.set_style(
                p.elevated, p.text_primary, p.hover, p.active, animate=True, duration_ms=TAB_ANIM_MS
            )
            self.tab_session_btn.set_style(
                p.canvas, p.text_secondary, p.hover, p.active, animate=True, duration_ms=TAB_ANIM_MS
            )
            slide_start = 6

        self.tab_host.pack_propagate(False)
        self.tab_host.configure(height=old_h)

        def _on_tab_step(t: float) -> None:
            cur_h = int(round(old_h + (new_h - old_h) * t))
            cur_x = int(round(slide_start * (1.0 - t)))
            self.tab_host.configure(height=cur_h)
            new_pane.place(x=cur_x, y=0, relwidth=1.0, height=new_h)

        def _on_tab_done() -> None:
            new_pane.place_forget()
            self.tab_host.pack_propagate(True)
            new_pane.pack(fill="both", expand=True)

        self.anims.start("tab", TAB_ANIM_MS, _on_tab_step, on_complete=_on_tab_done)

    def _apply_drawer_state_instant(self) -> None:
        self.anims.cancel("drawer")
        self.drawer.place_forget()
        self._apply_active_tab_instant()
        if self.details_open:
            self._drawer_open_frac = 1.0
            self.details_toggle.set_progress(1.0)
            self.drawer_viewport.pack_propagate(True)
            if not self.drawer_viewport.winfo_ismapped():
                self.drawer_viewport.pack(fill="both", expand=True)
            if not self.drawer.winfo_ismapped():
                self.drawer.pack(fill="both", expand=True)
        else:
            self._drawer_open_frac = 0.0
            self.details_toggle.set_progress(0.0)
            self.drawer.pack_forget()
            self.drawer_viewport.pack_forget()

    def _measure_drawer_natural_height(self) -> int:
        self.root.update_idletasks()
        return max(1, self.drawer.winfo_reqheight())

    def _toggle_details(self, *, animate: bool = True) -> None:
        self.details_open = not self.details_open
        if not self.details_open and self.reset_armed:
            self._disarm_reset_shift()
        self.refresh(schedule=False)

        if not animate:
            self._apply_drawer_state_instant()
            return

        # Settle any active tab glide before measuring drawer height
        if self.anims.is_active("tab"):
            self.anims.cancel("tab")
            self._apply_active_tab_instant()

        full_h = self._measure_drawer_natural_height()
        start_frac = self._drawer_open_frac
        end_frac = 1.0 if self.details_open else 0.0
        travel = abs(end_frac - start_frac)
        if travel < 0.01:
            self._apply_drawer_state_instant()
            return

        duration_ms = max(65.0, DRAWER_ANIM_MS * travel)

        # Pin drawer at full natural size inside viewport clipper so child widgets
        # never squish, overlap, or wrap while height animates smoothly.
        self.drawer.pack_forget()
        self.drawer_viewport.pack_propagate(False)
        init_h = max(1, int(round(full_h * start_frac))) if end_frac > start_frac else int(round(full_h * start_frac))
        self.drawer_viewport.configure(height=init_h)
        if not self.drawer_viewport.winfo_ismapped():
            self.drawer_viewport.pack(fill="x")
        self.drawer.place(x=0, y=0, relwidth=1.0, height=full_h)

        def _on_drawer_step(t: float) -> None:
            frac = start_frac + (end_frac - start_frac) * t
            self._drawer_open_frac = frac
            cur_h = int(round(full_h * frac))
            self.drawer_viewport.configure(height=max(1, cur_h) if frac > 0.0 else 0)
            self.details_toggle.set_progress(frac)

        def _on_drawer_done() -> None:
            self._drawer_open_frac = end_frac
            self.details_toggle.set_progress(end_frac)
            self.drawer.place_forget()
            if self.details_open:
                self.drawer_viewport.pack_propagate(True)
                self.drawer.pack(fill="both", expand=True)
            else:
                self.drawer.pack_forget()
                self.drawer_viewport.configure(height=0)
                self.drawer_viewport.pack_forget()

        self.anims.start(
            "drawer", duration_ms, _on_drawer_step, on_complete=_on_drawer_done
        )

    # ------------------------------------------------------------------
    # Reset Session (inline confirmation + automatic pre-reset SQLite backup)
    # ------------------------------------------------------------------
    def _arm_reset_shift(self) -> None:
        self.reset_armed = True
        self._render_reset_controls()
        self._set_status("Backup will be saved before resetting")
        if self._reset_arm_after_id is not None:
            try:
                self.root.after_cancel(self._reset_arm_after_id)
            except Exception:
                pass
        self._reset_arm_after_id = self.root.after(6000, self._disarm_reset_shift)

    def _disarm_reset_shift(self) -> None:
        if self._reset_arm_after_id is not None:
            try:
                self.root.after_cancel(self._reset_arm_after_id)
            except Exception:
                pass
            self._reset_arm_after_id = None
        if self.reset_armed:
            self.reset_armed = False
            if self.reset_host.winfo_exists():
                self._render_reset_controls()

    def _confirm_reset_shift(self) -> None:
        self._disarm_reset_shift()
        self.tracker.reset_shift()
        self._ui_cache.clear()

    # ------------------------------------------------------------------
    # Test Mode (isolated from production shift SQLite DB)
    # ------------------------------------------------------------------
    def set_test_mode(self, enabled: bool) -> None:
        if enabled == self.test_mode:
            return
        if enabled:
            self._live_tracker.tick(focused=False)
            self._live_tracker.flush()
            self._test_storage = Storage(":memory:")
            test_settings = replace(self._live_tracker.settings)
            self._test_storage.save_settings(test_settings)
            self._test_tracker = Tracker(
                self._test_storage,
                settings=test_settings,
                clock=self._live_tracker.clock,
                notify=self._set_status,
            )
            self.detector.invalidate_cache()
            snap = self.detector.poll()
            self._test_tracker.start(
                snap.focused, window_key=snap.window_key, window_label=snap.window_label
            )
            self.test_mode = True
            self.test_event_var.set("Test Mode active (shift DB untouched)")
            if not self.test_strip.winfo_ismapped():
                self.test_strip.pack(fill="x", pady=(SPACE_8, 0))
            self._set_status("Test Mode enabled")
        else:
            self.sandbox.close_all()
            if self._test_tracker is not None:
                self._test_tracker.shutdown()
            if self._test_storage is not None:
                self._test_storage.close()
            self._test_tracker = None
            self._test_storage = None
            self.test_mode = False
            if self.test_strip.winfo_ismapped():
                self.test_strip.pack_forget()
            self.detector.invalidate_cache()
            self._set_status("Live shift tracking resumed")
        self.test_mode_toggle.set_checked(self.test_mode)
        self._ui_cache.clear()

    def _spawn_mock_window(self) -> None:
        if not self.test_mode:
            self.set_test_mode(True)
        patterns = self.tracker.settings.window_title_patterns
        prefix = patterns[0] if patterns else "Ginger 2025"
        hwnd = self.sandbox.spawn(title_prefix=prefix)
        if hwnd is None:
            self._set_status(f"Limit of {MAX_SANDBOX_WINDOWS} mock windows reached")
        else:
            self.detector.scan_matching_windows()
            self._set_status(f"Opened mock window ({self.sandbox.count} active)")
        self.refresh(schedule=False)

    # ------------------------------------------------------------------
    # Actions & Preferences Persistence
    # ------------------------------------------------------------------
    def _guard(self, fn):
        def wrapped():
            try:
                fn()
            except Exception as exc:
                log.exception("UI action failed")
                self._set_status(f"Error: {exc}")
            self.refresh(schedule=False)
        return wrapped

    def _set_status(self, msg: str) -> None:
        log.info(msg)
        self.feedback_var.set(msg)

    def _toggle_pause(self) -> None:
        self.tracker.toggle_pause()

    def _toggle_autodl(self) -> None:
        new_state = not self.tracker.settings.auto_download
        self._live_tracker.set_auto_download(new_state)
        if self._test_tracker is not None:
            self._test_tracker.set_auto_download(new_state)
        self._set_status(f"Auto-DL {'on' if new_state else 'off'}")

    def _toggle_topmost(self) -> None:
        val = not self.topmost_var.get()
        self.topmost_var.set(val)
        self.root.attributes("-topmost", val)
        self.pin_toggle.set_checked(val)

    def _undo(self) -> None:
        if self.tracker.undo_last_submission() is None:
            self._set_status("Nothing to undo")

    def _rework(self) -> None:
        if self.tracker.flag_rework() is None:
            self._set_status("No submitted map to flag")

    def _parse_filter_inputs(self) -> tuple[list[str], list[str]]:
        titles = [p.strip() for p in self.title_filter_var.get().split(",") if p.strip()]
        procs = [p.strip() for p in self.proc_filter_var.get().split(",") if p.strip()]
        return titles, procs

    def _save_preferences(self) -> None:
        raw_hours = self.target_hours_var.get().strip()
        try:
            target_h = 0.0 if raw_hours == "" else float(raw_hours)
            idle_min = float(self.idle_entry_var.get().strip())
            autodl_delay = float(self.autodl_delay_var.get().strip())
        except ValueError:
            self._set_status("Enter valid numbers for target hours, idle, and Auto-DL")
            return
        if target_h < 0.0:
            self._set_status("Target hours must be 0 or greater")
            return
        titles, procs = self._parse_filter_inputs()
        if not titles and not procs:
            self._set_status("Specify a target process (e.g. ginger-2025.exe) or title")
            return
        new_settings = replace(
            self._live_tracker.settings,
            target_hours=target_h,
            idle_timeout_s=max(5.0, idle_min * 60.0),
            auto_download_delay_s=max(0.0, autodl_delay),
            window_title_patterns=titles,
            process_names=procs,
            theme=self.palette.name,
        )
        new_settings.validate()
        self.target_hours_var.set(_fmt_num(new_settings.target_hours))
        self._live_tracker.update_settings(new_settings)
        if self._test_tracker is not None:
            self._test_tracker.update_settings(replace(new_settings))
        self.detector.configure(new_settings.window_title_patterns, new_settings.process_names)
        matches = self.detector.scan_matching_windows()
        self._ui_cache.clear()
        self._set_status(f"Saved · {len(matches)} matching window(s)")

    _save_inline_settings = _save_preferences

    def _test_window_filter(self) -> None:
        p = self.palette
        titles, procs = self._parse_filter_inputs()
        if not titles and not procs:
            msg = "Enter a target process (e.g. ginger-2025.exe) or title"
            self.filter_test_var.set(msg)
            self.filter_test_lbl.configure(fg=p.text_secondary)
        else:
            matches = self.detector.scan_matching_windows(
                title_patterns=titles, process_names=procs, update_registry=False
            )
            if matches:
                preview = ", ".join(
                    f'{w.window_label} {w.exe_name or "?"} "{w.title[:22]}"' for w in matches[:5]
                )
                extra = f" (+{len(matches) - 5} more)" if len(matches) > 5 else ""
                msg = f"Matched {len(matches)} window(s): {preview}{extra}"
                self.filter_test_var.set(msg)
                self.filter_test_lbl.configure(fg=p.accent)
            else:
                last_t = self.detector.last_external_title or "(none)"
                last_e = self.detector.last_external_exe or "?"
                msg = f'0 windows matched · Last external: {last_e} "{last_t[:32]}"'
                self.filter_test_var.set(msg)
                self.filter_test_lbl.configure(fg=p.text_secondary)
        if not self.filter_test_lbl.winfo_ismapped():
            self.filter_test_lbl.pack(
                fill="x",
                pady=(6, 0),
                before=self.test_strip if self.test_mode else None,
            )

    def _copy_shift_summary(self) -> None:
        summary = format_shift_summary(self.tracker.day_metrics())
        self.root.clipboard_clear()
        self.root.clipboard_append(summary)
        self.root.update_idletasks()
        self._set_status("Shift summary copied")

    def _export(self) -> None:
        st = self._live_tracker.storage
        days = st.days_with_data() or [self._live_tracker.day_metrics().day]
        subs = [s for d in days for s in st.submissions_for_day(d)]
        metrics = [self._live_tracker.day_metrics(d) for d in days]
        files = export_files(self.paths.exports, subs, metrics, "all")
        self._set_status(f"Exported CSV to {files[0].parent}")

    # ------------------------------------------------------------------
    # Periodic loops
    # ------------------------------------------------------------------
    def pump(self) -> None:
        try:
            active_tracker = self.tracker
            while True:
                try:
                    ev = self.queue.get_nowait()
                except queue.Empty:
                    break
                snap = self.detector.inspect_hwnd(ev.hwnd) if ev.hwnd else self.detector.poll()
                active_tracker.on_input(
                    ev.classified,
                    snap.focused,
                    window_key=snap.window_key,
                    window_label=snap.window_label,
                )
                if self.test_mode:
                    self._record_test_diagnostic(ev, snap)
            self.focus_snap = self.detector.poll()
            live_keys = [w.window_key for w in self.focus_snap.matching_windows]
            active_tracker.prune_closed_windows(live_keys)
        except Exception:
            log.exception("pump failed")
        self.root.after(PUMP_MS, self.pump)

    def _record_test_diagnostic(self, ev: HookEvent, snap: FocusSnapshot) -> None:
        c = ev.classified
        hk = f" · {HOTKEY_LABELS[c.hotkey]}" if c.hotkey else ""
        if snap.focused:
            self.test_event_var.set(
                f"Input [{snap.window_label}]: {c.reason} ({'Active' if c.counts else 'ignored'}){hk}"
            )
        else:
            self.test_event_var.set(f"Input [unfocused]: {c.reason} (ignored)")

    def tick(self) -> None:
        try:
            if self.test_mode and self._test_tracker is not None:
                self._test_tracker.tick(
                    self.focus_snap.focused,
                    window_key=self.focus_snap.window_key,
                    window_label=self.focus_snap.window_label,
                )
                self._live_tracker.tick(focused=False)
            else:
                self._live_tracker.tick(
                    self.focus_snap.focused,
                    window_key=self.focus_snap.window_key,
                    window_label=self.focus_snap.window_label,
                )
        except Exception:
            log.exception("tick failed")
        self.root.after(TICK_MS, self.tick)

    def _set_cached(self, key: str, value: object, apply_fn) -> None:
        if self._ui_cache.get(key) != value:
            self._ui_cache[key] = value
            apply_fn()

    def refresh(self, schedule: bool = True) -> None:
        try:
            p = self.palette
            t = self.tracker
            m = t.day_metrics()
            state = t.state

            # 1. Anti-aliased status dot + smooth sans-serif status label
            st = p.status[state]
            label_txt = f"{st.label} · Test" if self.test_mode else st.label
            label_fg = p.text_primary if state is TimerState.ACTIVE else p.text_secondary
            self._set_cached(
                "status",
                (label_txt, st.dot, st.hollow, label_fg),
                lambda: (
                    self.status_dot.set_state(st.dot, st.hollow),
                    self.status_lbl.configure(text=label_txt, fg=label_fg),
                ),
            )

            # 2. Tabular timer (HH:MM:SS)
            hms = fmt_hms(m.active_s)
            self._set_cached("timer", hms, lambda: self.timer_var.set(hms))

            # 3. Tabular count & pace figures (units rendered in smooth sans-serif)
            maps_txt = str(m.net_maps)
            self._set_cached("maps", maps_txt, lambda: self.maps_var.set(maps_txt))
            pace_num = (
                "--"
                if m.maps_per_active_hour is None
                else f"{m.maps_per_active_hour:.1f}"
            )
            pace_full = f"{pace_num}/hr"
            self._set_cached(
                "pace",
                pace_num,
                lambda: (
                    self.pace_num_var.set(pace_num),
                    self.pace_var.set(pace_full),
                ),
            )

            # 4. 2 px bottom worktime hairline progress bar (smoothly glided)
            ratio = (
                max(0.0, min(1.0, m.work_progress_pct / 100.0))
                if m.has_work_target
                else 0.0
            )
            if ratio != self._target_work_ratio or self._ui_cache.get("work_ratio") != ratio:
                self._ui_cache["work_ratio"] = ratio
                self._animate_progress_line(ratio)

            # 5. Front-bar anti-aliased Pause / Resume icon+text button
            if state is TimerState.PAUSED:
                self.pause_btn.set_style(
                    p.elevated,
                    p.text_primary,
                    p.hover,
                    p.active,
                    border=p.accent,
                    text="Resume",
                    icon_kind="play",
                    animate=True,
                    duration_ms=BTN_PRESS_MS,
                )
            else:
                self.pause_btn.set_style(
                    p.canvas,
                    p.text_secondary,
                    p.hover,
                    p.active,
                    border=p.border,
                    text="Pause",
                    icon_kind="pause",
                    animate=True,
                    duration_ms=BTN_PRESS_MS,
                )

            self.autodl_toggle.set_checked(t.settings.auto_download)

            # 6. Drawer updates (when open or mid-collapse)
            if self.details_open or self._drawer_open_frac > 0.0:
                self.test_mode_toggle.set_checked(self.test_mode)

                if self.active_tab == TAB_SESSION:
                    if m.has_work_target:
                        nums_str = f"{hms} / {fmt_hms(m.target_s)}"
                        pct_str = f"({m.work_progress_pct:.1f}%)"
                        self.work_goal_nums_var.set(nums_str)
                        self.work_goal_pct_var.set(pct_str)
                        self.work_goal_left_var.set(f"{nums_str}  {pct_str}")
                        if m.remaining_s > 0:
                            self.work_goal_right_var.set(f"{fmt_hms(m.remaining_s)} remaining")
                        else:
                            over_s = max(0.0, m.active_s - m.target_s)
                            extra = f" (+{fmt_hms(over_s)})" if over_s >= 1.0 else ""
                            self.work_goal_right_var.set(f"Target reached{extra}")
                    else:
                        self.work_goal_nums_var.set(hms)
                        self.work_goal_pct_var.set("")
                        self.work_goal_left_var.set(hms)
                        self.work_goal_right_var.set("Target disabled")

                    idle_hms = fmt_hms(m.idle_s)
                    unfoc_hms = fmt_hms(m.unfocused_s)
                    paused_hms = fmt_hms(m.paused_s)
                    pace_detail = (
                        "--/hr"
                        if m.maps_per_active_hour is None
                        else f"{m.maps_per_active_hour:.2f}/hr"
                    )

                    self.d_vars["active"].set(hms)
                    self.d_vars["active_sub"].set(f"{m.net_maps} maps · {pace_detail}")
                    self.d_vars["idle_unfocused"].set(f"{idle_hms} / {unfoc_hms}")
                    self.d_vars["paused_sub"].set(f"Paused {paused_hms}")
                    self.d_vars["cycle"].set(fmt_duration(m.avg_cycle_s))
                    self.d_vars["cycle_sub"].set(
                        f"{m.hotkey_submissions} timed cycle(s)"
                        if m.hotkey_submissions
                        else "no timed cycles yet"
                    )
                    self.d_vars["topo"].set(
                        "--" if m.topology_rate is None else f"{m.topology_rate * 100:.0f}%"
                    )
                    self.d_vars["topo_sub"].set(
                        f"{m.topology_checked}/{m.hotkey_submissions} checked · {m.rework} rework"
                    )

                    self.d_vars["idle"].set(idle_hms)
                    self.d_vars["unfocused"].set(unfoc_hms)
                    self.d_vars["paused"].set(paused_hms)
                    self.d_vars["maps_detail"].set(str(m.net_maps))
                    self.d_vars["rate"].set(pace_detail)

                    last_sub = t.storage.last_live_submission()
                    if last_sub and last_sub.rework:
                        self.rework_btn.set_style(
                            p.danger_hover_bg,
                            p.danger_text,
                            p.hover,
                            p.active,
                            border=p.danger_text,
                            text="Rework Flagged",
                            icon_kind="check",
                            animate=True,
                            duration_ms=BTN_PRESS_MS,
                        )
                    else:
                        self.rework_btn.set_style(
                            p.elevated,
                            p.text_primary,
                            p.hover,
                            p.active,
                            border=p.border,
                            text="Flag Last as Rework",
                            icon_kind="rework",
                            animate=True,
                            duration_ms=BTN_PRESS_MS,
                        )

                    target_proc = ", ".join(t.settings.process_names) or "ginger-2025.exe"
                    wins = self.focus_snap.matching_windows
                    if wins:
                        slots = ", ".join(w.window_label for w in wins)
                        if self.focus_snap.focused:
                            active_part = f"Focused: {self.focus_snap.window_label}"
                        elif t.active_window_label:
                            active_part = f"Last active: {t.active_window_label}"
                        else:
                            active_part = "Focused: none"
                        task = t.current_task
                        task_part = ""
                        if task is not None:
                            topo_tag = " · topo checked" if task.topology_checked else ""
                            task_part = (
                                f" · Task {fmt_duration(t.current_task_elapsed())}{topo_tag}"
                            )
                        self.windows_var.set(
                            f"{target_proc} · {len(wins)} open ({slots}) · {active_part}{task_part}"
                        )
                    else:
                        self.windows_var.set(f"{target_proc} · 0 windows detected")
        except Exception:
            log.exception("refresh failed")
        if schedule:
            self.root.after(REFRESH_MS, self.refresh)

    def run(self) -> None:
        self.focus_snap = self.detector.poll()
        self._live_tracker.start(
            False if self.test_mode else self.focus_snap.focused,
            window_key="" if self.test_mode else self.focus_snap.window_key,
            window_label="" if self.test_mode else self.focus_snap.window_label,
        )
        self.root.after(PUMP_MS, self.pump)
        self.root.after(TICK_MS, self.tick)
        self.refresh()
        self.root.mainloop()

    def on_close(self) -> None:
        try:
            self.anims.cancel_all()
            self._disarm_reset_shift()
            if self.hooks:
                self.hooks.stop()
            if self.test_mode:
                self.set_test_mode(False)
            self._live_tracker.shutdown()
            self.icons.clear()
        finally:
            self.root.destroy()
