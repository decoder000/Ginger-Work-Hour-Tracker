"""Daily metrics (pure computation over stored rows).

Submitted map counts and live pace (maps/hr) are factual shift readouts with
no map quota attached. Target worktime in hours (supporting decimals such as
6 or 6.5, or 0 when disabled) is the sole shift goal.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Iterable, Mapping

from .state_machine import Bucket
from .storage import SubmissionRow


@dataclass(frozen=True)
class DailyMetrics:
    day: str
    active_s: float
    idle_s: float
    paused_s: float
    unfocused_s: float
    hotkey_submissions: int     # live (not undone) Ctrl+A submissions
    undone: int                 # submissions that were undone
    manual_plus: int
    manual_minus: int
    net_maps: int               # factual net maps submitted
    rework: int                 # live maps flagged Rework / Returned
    accepted_maps: int          # net_maps - rework
    maps_per_active_hour: float | None
    avg_cycle_s: float | None
    topology_checked: int
    topology_rate: float | None  # fraction 0..1 of live hotkey submissions
    target_hours: float = 6.0
    target_s: float = 21600.0
    remaining_s: float = 21600.0
    work_progress_pct: float = 0.0

    @property
    def active_hours(self) -> float:
        return self.active_s / 3600.0

    @property
    def remaining_hours(self) -> float:
        return self.remaining_s / 3600.0

    @property
    def has_work_target(self) -> bool:
        return self.target_s > 0.0

    def as_dict(self) -> dict:
        d = asdict(self)
        d["active_hours"] = round(self.active_hours, 4)
        d["remaining_hours"] = round(self.remaining_hours, 4)
        return d


def compute_daily_metrics(
    day: str,
    buckets: Mapping[Bucket, float],
    submissions: Iterable[SubmissionRow],
    target_hours: float = 6.0,
) -> DailyMetrics:
    live_hotkey: list[SubmissionRow] = []
    undone = manual_plus = manual_minus = rework = net = 0
    for s in submissions:
        if s.undone_at is not None:
            undone += 1
            continue
        net += s.delta
        if s.kind == "hotkey":
            live_hotkey.append(s)
        elif s.delta > 0:
            manual_plus += 1
        else:
            manual_minus += 1
        if s.rework and s.delta > 0:
            rework += 1

    active_s = max(0.0, float(buckets.get(Bucket.ACTIVE, 0.0)))
    active_h = active_s / 3600.0
    cycles = [s.cycle_seconds for s in live_hotkey if s.cycle_seconds is not None]
    topo = sum(1 for s in live_hotkey if s.topology_checked)

    clean_target_h = max(0.0, float(target_hours))
    target_s = clean_target_h * 3600.0
    remaining_s = max(0.0, target_s - active_s) if target_s > 0.0 else 0.0
    work_pct = (100.0 * active_s / target_s) if target_s > 0.0 else 0.0

    return DailyMetrics(
        day=day,
        active_s=active_s,
        idle_s=float(buckets.get(Bucket.IDLE, 0.0)),
        paused_s=float(buckets.get(Bucket.PAUSED, 0.0)),
        unfocused_s=float(buckets.get(Bucket.UNFOCUSED, 0.0)),
        hotkey_submissions=len(live_hotkey),
        undone=undone,
        manual_plus=manual_plus,
        manual_minus=manual_minus,
        net_maps=net,
        rework=rework,
        accepted_maps=net - rework,
        maps_per_active_hour=(net / active_h) if active_h > 0.0 else None,
        avg_cycle_s=(sum(cycles) / len(cycles)) if cycles else None,
        topology_checked=topo,
        topology_rate=(topo / len(live_hotkey)) if live_hotkey else None,
        target_hours=clean_target_h,
        target_s=target_s,
        remaining_s=remaining_s,
        work_progress_pct=work_pct,
    )
