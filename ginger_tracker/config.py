"""User-configurable settings.

Settings are persisted as key/value rows in the SQLite ``settings`` table
(see :mod:`ginger_tracker.storage`), so they share the database's atomic,
transactional guarantees and are included in every backup snapshot.
"""

from __future__ import annotations

import json
import math
from dataclasses import asdict, dataclass, field, fields

DEFAULT_PROCESS_NAME = "ginger-2025.exe"
VALID_THEMES = ("dark", "light")


@dataclass
class Settings:
    # Seconds with no counting action (while focused) before auto-idle.
    idle_timeout_s: float = 180.0
    # Daily active worktime target in hours (supports decimals like 6.5, or 0 to disable).
    target_hours: float = 6.0
    # UI appearance theme ("dark" or "light"), persisted across launches.
    theme: str = "dark"
    # Auto-start the next task cycle after a Ctrl+A submission.
    auto_download: bool = False
    # Delay before the auto-started task cycle begins.
    auto_download_delay_s: float = 1.5
    # Minimum spacing between two accepted Ctrl+A submissions.
    submit_debounce_s: float = 1.5
    # Primary foreground matching: any window owned by an executable in
    # ``process_names`` (case-insensitive, default ``ginger-2025.exe``) counts
    # as a Ginger 2025 window. ``window_title_patterns`` provides an optional
    # window-title substring override for test windows or custom setups.
    process_names: list[str] = field(default_factory=lambda: [DEFAULT_PROCESS_NAME])
    window_title_patterns: list[str] = field(default_factory=list)
    # Backups.
    backup_interval_min: float = 15.0
    backup_keep: int = 30
    # How often accumulated time is flushed to disk (seconds).
    flush_interval_s: float = 2.0

    # ---- serialisation -------------------------------------------------
    def to_rows(self) -> dict[str, str]:
        return {k: json.dumps(v) for k, v in asdict(self).items()}

    @classmethod
    def from_rows(cls, rows: dict[str, str]) -> "Settings":
        s = cls()
        known = {f.name for f in fields(cls)}
        for key, raw in rows.items():
            if key not in known:
                continue
            try:
                setattr(s, key, json.loads(raw))
            except (ValueError, TypeError):
                pass
        s.validate()
        return s

    def validate(self) -> None:
        self.idle_timeout_s = max(5.0, float(self.idle_timeout_s))
        th = float(self.target_hours)
        self.target_hours = 0.0 if (not math.isfinite(th) or th < 0.0) else round(min(th, 24.0), 4)
        theme_norm = str(self.theme or "dark").strip().casefold()
        self.theme = theme_norm if theme_norm in VALID_THEMES else "dark"
        self.auto_download = bool(self.auto_download)
        self.auto_download_delay_s = max(0.0, float(self.auto_download_delay_s))
        self.submit_debounce_s = max(0.0, float(self.submit_debounce_s))
        self.backup_interval_min = max(1.0, float(self.backup_interval_min))
        self.backup_keep = max(1, int(self.backup_keep))
        self.flush_interval_s = max(0.5, float(self.flush_interval_s))
        self.process_names = [str(p).strip() for p in self.process_names if str(p).strip()]
        self.window_title_patterns = [str(p).strip() for p in self.window_title_patterns if str(p).strip()]
        if not self.process_names and not self.window_title_patterns:
            self.process_names = [DEFAULT_PROCESS_NAME]
