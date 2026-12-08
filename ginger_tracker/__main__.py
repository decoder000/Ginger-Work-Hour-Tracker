"""Command-line entry point: ``python -m ginger_tracker``."""

from __future__ import annotations

import argparse
import io
import json
import sys

from .bootstrap import open_storage, setup_logging
from .export import export_files
from .paths import get_paths
from .summary import format_shift_summary
from .timeutil import fmt_duration, local_day, system_clock
from .tracker import Tracker


def _print_report(tracker: Tracker, day: str) -> None:
    m = tracker.day_metrics(day)
    print(f"Ginger Tracker report for {m.day}")
    if m.has_work_target:
        print(
            f"  Active      {fmt_duration(m.active_s)} / {fmt_duration(m.target_s)}  "
            f"({m.work_progress_pct:.1f}%, remaining {fmt_duration(m.remaining_s)})"
        )
    else:
        print(f"  Active      {fmt_duration(m.active_s)}  ({m.active_hours:.2f} h)")
    print(f"  Idle        {fmt_duration(m.idle_s)}")
    print(f"  Paused      {fmt_duration(m.paused_s)}")
    print(f"  Unfocused   {fmt_duration(m.unfocused_s)}")
    print(f"  Submitted   {m.net_maps} maps")
    print(f"  Rework      {m.rework}   Accepted {m.accepted_maps}   Undone {m.undone}")
    rate = "--" if m.maps_per_active_hour is None else f"{m.maps_per_active_hour:.2f}"
    topo = "--" if m.topology_rate is None else f"{m.topology_rate * 100:.0f}%"
    print(f"  Maps/act.hr {rate}   Avg cycle {fmt_duration(m.avg_cycle_s)}   Topology rate {topo}")


def main(argv: list[str] | None = None) -> int:
    # Under PyInstaller --windowed (console=False), stdout/stderr are None.
    if sys.stdout is None:
        sys.stdout = io.StringIO()
    if sys.stderr is None:
        sys.stderr = io.StringIO()

    p = argparse.ArgumentParser(prog="ginger_tracker", description="Ginger 2025 session tracker")
    p.add_argument("--data-dir", help="override data directory (default %%LOCALAPPDATA%%\\GingerTracker)")
    p.add_argument("--report", nargs="?", const="today", metavar="YYYY-MM-DD",
                   help="print daily metrics and exit")
    p.add_argument("--summary", nargs="?", const="today", metavar="YYYY-MM-DD",
                   help="print formatted shift summary and exit")
    p.add_argument("--json", action="store_true", help="with --report, print JSON")
    p.add_argument("--export", action="store_true", help="export all data to CSV and exit")
    p.add_argument("--backup", action="store_true", help="create a backup snapshot and exit")
    p.add_argument("--test-mode", action="store_true",
                   help="start UI in isolated Test Mode (practice input/hotkeys without touching shift DB)")
    p.add_argument("--no-hooks", action="store_true", help="run the UI without input hooks")
    p.add_argument("--verbose", action="store_true")
    args = p.parse_args(argv)

    paths = get_paths(args.data_dir)
    setup_logging(paths, args.verbose)
    storage = open_storage(paths)
    tracker = Tracker(storage, backups_dir=paths.backups)

    if args.report or args.summary or args.export or args.backup:
        try:
            if args.report:
                day = local_day(system_clock()) if args.report == "today" else args.report
                if args.json:
                    print(json.dumps(tracker.day_metrics(day).as_dict(), indent=2))
                else:
                    _print_report(tracker, day)
            if args.summary:
                day = local_day(system_clock()) if args.summary == "today" else args.summary
                print(format_shift_summary(tracker.day_metrics(day)))
            if args.export:
                days = storage.days_with_data()
                subs = [s for d in days for s in storage.submissions_for_day(d)]
                for f in export_files(paths.exports, subs, [tracker.day_metrics(d) for d in days], "all"):
                    print(f"exported {f}")
            if args.backup:
                print(f"backup {tracker.backup('manual')}")
        finally:
            storage.close()
        return 0

    from .win32_input import acquire_single_instance, focus_existing_instance
    if not acquire_single_instance():
        focus_existing_instance()
        print("Ginger Tracker is already running.", file=sys.stderr)
        return 0

    from .app import TrackerApp
    try:
        TrackerApp(
            tracker, paths, use_hooks=not args.no_hooks, start_in_test_mode=args.test_mode
        ).run()
    finally:
        storage.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
