"""Shared test fixtures."""

import shutil
import tempfile
from datetime import datetime
from pathlib import Path

from ginger_tracker.config import Settings
from ginger_tracker.paths import get_paths
from ginger_tracker.storage import Storage
from ginger_tracker.tracker import Tracker

T0 = datetime(2026, 12, 7, 9, 0, 0).timestamp()
DAY = "2026-12-07"


class FakeClock:
    def __init__(self, t: float = T0) -> None:
        self.t = t

    def __call__(self) -> float:
        return self.t

    def advance(self, s: float) -> float:
        self.t += s
        return self.t


class TrackerEnv:
    """Temporary data dir + storage + tracker driven by a fake clock."""

    def __init__(self, **settings_overrides) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="ginger_test_"))
        self.paths = get_paths(self.tmp)
        self.clock = FakeClock()
        self.storage = Storage(self.paths.db_file)
        s = Settings(**settings_overrides)
        self.storage.save_settings(s)
        self.tracker = self.new_tracker()

    def new_tracker(self) -> Tracker:
        return Tracker(self.storage, clock=self.clock, backups_dir=self.paths.backups,
                       notify=lambda m: None)

    def reopen(self) -> None:
        """Simulate a process crash + restart (no shutdown called)."""
        self.storage.conn.close()
        self.storage = Storage(self.paths.db_file)
        self.tracker = self.new_tracker()

    def cleanup(self) -> None:
        try:
            self.storage.conn.close()
        except Exception:
            pass
        shutil.rmtree(self.tmp, ignore_errors=True)
