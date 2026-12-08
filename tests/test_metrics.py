import unittest

from ginger_tracker.metrics import compute_daily_metrics
from ginger_tracker.state_machine import Bucket
from ginger_tracker.storage import SubmissionRow

DAY = "2026-12-07"
_id = 0


def sub(delta=1, kind="hotkey", topo=False, cycle=None, undone=False, rework=False):
    global _id
    _id += 1
    return SubmissionRow(
        _id, 1, None, DAY, 1000.0 + _id, delta, kind, topo, cycle,
        2000.0 if undone else None, rework, None,
    )


class MetricsTests(unittest.TestCase):
    def test_full_day_with_decimal_target_hours_and_no_map_target(self):
        subs = [
            sub(topo=True, cycle=600),
            sub(topo=True, cycle=900),
            sub(topo=False, cycle=300),
            sub(topo=True, cycle=1200, undone=True),  # undone: ignored
            sub(rework=True, topo=True, cycle=600),
            sub(kind="manual"),
            sub(kind="manual", delta=-1),
        ]
        # 3.25 hours active out of 6.5 hours target -> 50.0% complete, 3.25 hours remaining
        buckets = {
            Bucket.ACTIVE: 3.25 * 3600,
            Bucket.IDLE: 600,
            Bucket.PAUSED: 300,
            Bucket.UNFOCUSED: 900,
        }
        m = compute_daily_metrics(DAY, buckets, subs, target_hours=6.5)

        # Ensure map-target fields do not exist on DailyMetrics
        self.assertFalse(hasattr(m, "target"))
        self.assertFalse(hasattr(m, "progress_pct"))

        self.assertEqual(m.hotkey_submissions, 4)
        self.assertEqual(m.net_maps, 4)
        self.assertEqual(m.undone, 1)
        self.assertEqual(m.rework, 1)
        self.assertEqual(m.accepted_maps, 3)
        self.assertAlmostEqual(m.active_hours, 3.25)
        self.assertAlmostEqual(m.target_hours, 6.5)
        self.assertAlmostEqual(m.target_s, 6.5 * 3600)
        self.assertAlmostEqual(m.remaining_hours, 3.25)
        self.assertAlmostEqual(m.remaining_s, 3.25 * 3600)
        self.assertAlmostEqual(m.work_progress_pct, 50.0)
        self.assertTrue(m.has_work_target)
        self.assertAlmostEqual(m.maps_per_active_hour, 4 / 3.25)
        self.assertAlmostEqual(m.avg_cycle_s, 600.0)
        self.assertEqual(m.topology_checked, 3)
        self.assertAlmostEqual(m.topology_rate, 0.75)
        self.assertEqual(m.idle_s, 600)

    def test_empty_day_has_no_division_errors(self):
        m = compute_daily_metrics(DAY, {}, [], target_hours=6.0)
        self.assertEqual(m.net_maps, 0)
        self.assertIsNone(m.maps_per_active_hour)
        self.assertIsNone(m.avg_cycle_s)
        self.assertIsNone(m.topology_rate)
        self.assertAlmostEqual(m.remaining_hours, 6.0)
        self.assertAlmostEqual(m.work_progress_pct, 0.0)

    def test_disabled_worktime_target_and_worktime_overshoot(self):
        # target_hours = 0 -> target disabled
        m_off = compute_daily_metrics(DAY, {Bucket.ACTIVE: 1800}, [sub(), sub()], target_hours=0)
        self.assertFalse(m_off.has_work_target)
        self.assertEqual(m_off.work_progress_pct, 0.0)
        self.assertEqual(m_off.remaining_s, 0.0)
        self.assertAlmostEqual(m_off.maps_per_active_hour, 4.0)

        # active_s exceeds target_hours -> remaining_s clamps to 0, pct > 100%
        m_over = compute_daily_metrics(DAY, {Bucket.ACTIVE: 3 * 3600}, [sub()], target_hours=2.0)
        self.assertTrue(m_over.has_work_target)
        self.assertEqual(m_over.remaining_s, 0.0)
        self.assertAlmostEqual(m_over.work_progress_pct, 150.0)

    def test_cycles_without_task_are_excluded_from_average(self):
        m = compute_daily_metrics(DAY, {}, [sub(cycle=None), sub(cycle=400)], target_hours=6.0)
        self.assertAlmostEqual(m.avg_cycle_s, 400.0)


if __name__ == "__main__":
    unittest.main()
