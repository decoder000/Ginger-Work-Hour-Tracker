"""Debounce helper used for the Ctrl+A submit hotkey."""

from __future__ import annotations


class Debouncer:
    """Accepts an event only if at least ``interval_s`` seconds have passed
    since the previously *accepted* event.

    Measuring from the last accepted event (not the last attempt) means a
    burst of key-repeats cannot starve a genuine later submission forever,
    while any double-tap inside the window is dropped.
    """

    def __init__(self, interval_s: float) -> None:
        self.interval_s = float(interval_s)
        self._last_accepted: float | None = None

    def try_accept(self, now: float) -> bool:
        last = self._last_accepted
        # abs() also guards against small backwards wall-clock adjustments.
        if last is not None and abs(now - last) < self.interval_s:
            return False
        self._last_accepted = now
        return True

    def reset(self) -> None:
        self._last_accepted = None

    @property
    def last_accepted(self) -> float | None:
        return self._last_accepted
