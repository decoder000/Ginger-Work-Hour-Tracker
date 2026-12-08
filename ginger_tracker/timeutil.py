"""Time helpers. All timestamps in the app are POSIX epoch seconds (float)."""

from __future__ import annotations

import time
from datetime import date, datetime, timedelta
from typing import Callable, Iterator

Clock = Callable[[], float]


def system_clock() -> float:
    return time.time()


def local_day(ts: float) -> str:
    """ISO local calendar date (YYYY-MM-DD) for a timestamp."""
    return datetime.fromtimestamp(ts).date().isoformat()


def next_local_midnight(ts: float) -> float:
    d = datetime.fromtimestamp(ts).date() + timedelta(days=1)
    return datetime(d.year, d.month, d.day).timestamp()


def split_by_day(start: float, end: float) -> Iterator[tuple[str, float]]:
    """Yield (day, seconds) chunks of the interval [start, end) split at
    local midnight boundaries. Empty or negative intervals yield nothing."""
    while end > start:
        boundary = next_local_midnight(start)
        chunk_end = min(end, boundary)
        yield local_day(start), chunk_end - start
        start = chunk_end


def today_str(clock: Clock = system_clock) -> str:
    return local_day(clock())


def parse_day(day: str) -> date:
    return date.fromisoformat(day)


def fmt_duration(seconds: float | None) -> str:
    if seconds is None:
        return "--"
    seconds = int(round(max(0.0, seconds)))
    h, rem = divmod(seconds, 3600)
    m, s = divmod(rem, 60)
    return f"{h:d}:{m:02d}:{s:02d}"


def fmt_hms(seconds: float | None) -> str:
    """Strict HH:MM:SS formatter (zero-padded 2+ digit hours)."""
    if seconds is None:
        return "--:--:--"
    seconds = int(round(max(0.0, seconds)))
    h, rem = divmod(seconds, 3600)
    m, s = divmod(rem, 60)
    return f"{h:02d}:{m:02d}:{s:02d}"
