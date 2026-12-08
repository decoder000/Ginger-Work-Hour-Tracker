"""Lightweight, zero-idle-CPU UI animation primitives for Tkinter.

Design guarantees
-----------------
* Wall-clock driven (``time.perf_counter``) with cubic ease-out curves — no
  bounce/overshoot clutter and consistent duration regardless of frame drops.
* Channel-keyed superseding: starting a transition on an active channel
  immediately cancels the previous timer on that channel so rapid clicks or
  toggles reverse/update cleanly without timer pile-ups.
* Zero idle overhead: ``after`` timers run ONLY while a transition is in flight
  and stop completely the instant ``t >= 1.0``.
"""

from __future__ import annotations

import time
import tkinter as tk
from dataclasses import dataclass
from typing import Callable

ClockFn = Callable[[], float]

FRAME_MS = 16  # 60 fps while animating; 0 timers when idle


def ease_out_cubic(t: float) -> float:
    """Crisp ease-out curve (fast initial response, smooth settle, no overshoot)."""
    if t <= 0.0:
        return 0.0
    if t >= 1.0:
        return 1.0
    inv = 1.0 - t
    return 1.0 - (inv * inv * inv)


def parse_hex_rgb(hex_color: str) -> tuple[int, int, int]:
    h = hex_color.lstrip("#")
    return int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16)


def lerp_hex(color_a: str, color_b: str, t: float) -> str:
    """Linearly interpolate between two ``#RRGGBB`` colors at ``t`` in [0..1]."""
    if t <= 0.0:
        return color_a
    if t >= 1.0:
        return color_b
    ar, ag, ab = parse_hex_rgb(color_a)
    br, bg, bb = parse_hex_rgb(color_b)
    r = int(round(ar + (br - ar) * t))
    g = int(round(ag + (bg - ag) * t))
    b = int(round(ab + (bb - ab) * t))
    return f"#{r:02X}{g:02X}{b:02X}"


@dataclass
class _Track:
    key: str
    start_ts: float
    duration_s: float
    on_update: Callable[[float], None]
    on_complete: Callable[[], None] | None
    easing: Callable[[float], float]
    after_id: str | None = None


class AnimationController:
    """Manages active UI transitions and guarantees zero timers when idle."""

    def __init__(
        self,
        host: tk.Misc,
        clock: ClockFn = time.perf_counter,
        frame_ms: int = FRAME_MS,
    ) -> None:
        self._host = host
        self._clock = clock
        self._frame_ms = max(8, int(frame_ms))
        self._tracks: dict[str, _Track] = {}

    @property
    def active_count(self) -> int:
        return len(self._tracks)

    def is_active(self, key: str) -> bool:
        return key in self._tracks

    def start(
        self,
        key: str,
        duration_ms: float,
        on_update: Callable[[float], None],
        *,
        on_complete: Callable[[], None] | None = None,
        easing: Callable[[float], float] = ease_out_cubic,
    ) -> None:
        """Start or supersede transition ``key``.

        ``on_update(eased_progress)`` is called immediately at ``0.0`` and on
        each animation frame up to ``1.0``, after which ``on_complete()`` runs
        and the timer stops completely.
        """
        self.cancel(key)
        if duration_ms <= 0:
            on_update(1.0)
            if on_complete is not None:
                on_complete()
            return

        track = _Track(
            key=key,
            start_ts=self._clock(),
            duration_s=duration_ms / 1000.0,
            on_update=on_update,
            on_complete=on_complete,
            easing=easing,
        )
        self._tracks[key] = track
        on_update(0.0)
        # Ensure track wasn't synchronously cancelled inside on_update(0.0)
        if self._tracks.get(key) is track:
            self._schedule_next(track)

    def _schedule_next(self, track: _Track) -> None:
        try:
            track.after_id = self._host.after(
                self._frame_ms, lambda: self._step(track)
            )
        except tk.TclError:
            self._tracks.pop(track.key, None)

    def _step(self, track: _Track) -> None:
        track.after_id = None
        if self._tracks.get(track.key) is not track:
            return
        elapsed = max(0.0, self._clock() - track.start_ts)
        raw_t = min(1.0, elapsed / track.duration_s) if track.duration_s > 0 else 1.0
        eased = track.easing(raw_t)
        try:
            track.on_update(eased)
        except tk.TclError:
            self._tracks.pop(track.key, None)
            return

        if raw_t >= 1.0:
            if self._tracks.get(track.key) is track:
                self._tracks.pop(track.key, None)
                if track.on_complete is not None:
                    try:
                        track.on_complete()
                    except tk.TclError:
                        pass
        else:
            if self._tracks.get(track.key) is track:
                self._schedule_next(track)

    def step_all_for_test(self) -> None:
        """Advance all active tracks once using the injected clock (for tests)."""
        for track in list(self._tracks.values()):
            if track.after_id is not None:
                try:
                    self._host.after_cancel(track.after_id)
                except Exception:
                    pass
                track.after_id = None
            self._step(track)

    def finish_all(self) -> None:
        """Snap all active transitions cleanly to their final state and stop timers."""
        for key in list(self._tracks.keys()):
            track = self._tracks.pop(key, None)
            if track is None:
                continue
            if track.after_id is not None:
                try:
                    self._host.after_cancel(track.after_id)
                except Exception:
                    pass
                track.after_id = None
            try:
                track.on_update(1.0)
                if track.on_complete is not None:
                    track.on_complete()
            except tk.TclError:
                pass

    def cancel(self, key: str) -> None:
        track = self._tracks.pop(key, None)
        if track is not None and track.after_id is not None:
            try:
                self._host.after_cancel(track.after_id)
            except Exception:
                pass
            track.after_id = None

    def cancel_all(self) -> None:
        for key in list(self._tracks.keys()):
            self.cancel(key)
