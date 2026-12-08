"""CSV exports (written atomically into the exports directory)."""

from __future__ import annotations

import csv
import io
from datetime import datetime
from pathlib import Path
from typing import Iterable

from .fsutil import write_atomic
from .metrics import DailyMetrics
from .storage import SubmissionRow


def _iso(ts: float | None) -> str:
    return datetime.fromtimestamp(ts).isoformat(timespec="seconds") if ts else ""


def submissions_csv(rows: Iterable[SubmissionRow]) -> str:
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\n")
    w.writerow(["id", "day", "submitted_at", "delta", "kind", "window", "task_id",
                "topology_checked", "cycle_seconds", "undone_at", "rework", "note"])
    for r in rows:
        w.writerow([r.id, r.day, _iso(r.submitted_at), r.delta, r.kind, r.window_label or "",
                    r.task_id or "", int(r.topology_checked),
                    "" if r.cycle_seconds is None else round(r.cycle_seconds, 1),
                    _iso(r.undone_at), int(r.rework), r.note or ""])
    return buf.getvalue()


def daily_summary_csv(metrics: Iterable[DailyMetrics]) -> str:
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\n")
    cols = [
        "day",
        "active_hours",
        "target_hours",
        "remaining_hours",
        "work_progress_pct",
        "idle_s",
        "paused_s",
        "unfocused_s",
        "net_maps",
        "hotkey_submissions",
        "manual_plus",
        "manual_minus",
        "undone",
        "rework",
        "accepted_maps",
        "maps_per_active_hour",
        "avg_cycle_s",
        "topology_rate",
    ]
    w.writerow(cols)
    for m in metrics:
        d = m.as_dict()
        w.writerow([
            ("" if d[c] is None else (round(d[c], 3) if isinstance(d[c], float) else d[c]))
            for c in cols
        ])
    return buf.getvalue()


def export_files(exports_dir: Path, submissions: list[SubmissionRow],
                 metrics: list[DailyMetrics], tag: str) -> list[Path]:
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    exports_dir = Path(exports_dir)
    return [
        write_atomic(exports_dir / f"submissions_{tag}_{stamp}.csv", submissions_csv(submissions)),
        write_atomic(exports_dir / f"daily_summary_{tag}_{stamp}.csv", daily_summary_csv(metrics)),
    ]
