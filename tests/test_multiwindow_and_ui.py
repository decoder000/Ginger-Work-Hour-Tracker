import unittest

from ginger_tracker.focus import WindowRegistry, hwnd_key, window_matches
from ginger_tracker.input_rules import Classified, Hotkey
from ginger_tracker.metrics import compute_daily_metrics
from ginger_tracker.state_machine import Bucket, TimerState
from ginger_tracker.summary import format_shift_summary
from ginger_tracker.timeutil import fmt_hms

from .helpers import DAY, TrackerEnv

KEY = Classified(True, "key_press")
DRAG = Classified(True, "drag")
WHEEL = Classified(True, "wheel")
HOVER = Classified(False, "hover")


def hotkey(h: Hotkey) -> Classified:
    return Classified(True, "key_press", h)


class WindowRegistryAndMatchingTests(unittest.TestCase):
    def test_window_matching_title_and_exe(self):
        self.assertTrue(
            window_matches("Ginger 2025 - Tile 4812", "", ["Ginger 2025"], [])
        )
        self.assertTrue(
            window_matches("Map Editor", r"C:\Apps\Ginger2025\Ginger.exe", ["Ginger 2025"], ["ginger.exe"])
        )
        self.assertTrue(
            window_matches("Map Editor", r"C:\Apps\Ginger2025\Ginger.exe", [], ["Ginger"])
        )
        self.assertFalse(
            window_matches("Ginger Tracker", r"C:\Program Files\GingerTracker\GingerTracker.exe",
                           ["Ginger 2025"], ["Ginger.exe"])
        )

    def test_registry_assigns_stable_slots_for_five_windows(self):
        reg = WindowRegistry()
        keys = [hwnd_key(0x100 + i) for i in range(5)]
        labels = [reg.register(k, f"Ginger 2025 #{i + 1}") for i, k in enumerate(keys)]
        self.assertEqual(labels, ["W1", "W2", "W3", "W4", "W5"])
        # Re-registering keeps the same slot
        self.assertEqual(reg.register(keys[2], "Ginger 2025 #3 edited"), "W3")
        # Closing W2 and W4 frees slots 2 and 4 without renumbering W1, W3, W5
        closed = reg.sync_live_keys([keys[0], keys[2], keys[4]])
        self.assertEqual(set(closed), {keys[1], keys[3]})
        self.assertEqual(reg.label_for(keys[2]), "W3")
        self.assertEqual(reg.label_for(keys[4]), "W5")
        # Next opened window takes lowest free slot (W2)
        self.assertEqual(reg.register(hwnd_key(0x999), "Ginger 2025 new"), "W2")


class ConcurrentMultiWindowTrackerTests(unittest.TestCase):
    def setUp(self):
        self.env = TrackerEnv(auto_download=True, auto_download_delay_s=1.5)
        self.t = self.env.tracker
        self.clock = self.env.clock
        self.wins = [(f"hwnd:{100 + i:x}", f"W{i}") for i in range(1, 5)]
        w1_k, w1_l = self.wins[0]
        self.t.start(focused=True, window_key=w1_k, window_label=w1_l)

    def tearDown(self):
        self.env.cleanup()

    def test_four_concurrent_windows_isolate_cycles_and_topology(self):
        (w1, l1), (w2, l2), (w3, l3), (w4, l4) = self.wins

        # Start tasks at staggered times across 4 concurrent Ginger 2025 windows
        self.t.on_input(hotkey(Hotkey.NEW_TASK), True, w1, l1)
        self.clock.advance(20)
        self.t.on_input(hotkey(Hotkey.NEW_TASK), True, w2, l2)
        self.clock.advance(30)
        self.t.on_input(hotkey(Hotkey.NEW_TASK), True, w3, l3)
        self.clock.advance(10)
        self.t.on_input(hotkey(Hotkey.NEW_TASK), True, w4, l4)

        # Hover in W1 does not count; drag & wheel in W1/W2 do count
        self.t.on_input(HOVER, True, w1, l1)
        self.t.on_input(DRAG, True, w1, l1)
        self.clock.advance(40)
        self.t.on_input(WHEEL, True, w2, l2)

        # Topology check only in W1 and W3 (not W2)
        self.t.on_input(hotkey(Hotkey.TOPOLOGY_CHECK), True, w1, l1)
        self.t.on_input(hotkey(Hotkey.TOPOLOGY_CHECK), True, w3, l3)

        # Submit W2 first (started at +20, now at +100 -> 80 s cycle, topo=False)
        self.t.on_input(hotkey(Hotkey.SUBMIT_MAP), True, w2, l2)
        # Accidental rapid repeat in W2 after 0.3 s is debounced!
        self.clock.advance(0.3)
        self.t.on_input(hotkey(Hotkey.SUBMIT_MAP), True, w2, l2)
        self.assertEqual(self.t.day_metrics(DAY).net_maps, 1)

        # Switch immediately to W1 and submit W1 (started at +0, now at +100.3 -> 100.3 s, topo=True)
        self.clock.advance(0.2)
        self.t.on_input(hotkey(Hotkey.SUBMIT_MAP), True, w1, l1)
        self.assertEqual(self.t.day_metrics(DAY).net_maps, 2)

        # W3 and W4 tasks are still open and untouched!
        self.assertIsNotNone(self.t.open_task_for(w3))
        self.assertTrue(self.t.open_task_for(w3).topology_checked)
        self.assertIsNotNone(self.t.open_task_for(w4))
        self.assertFalse(self.t.open_task_for(w4).topology_checked)

        subs = self.env.storage.submissions_for_day(DAY)
        self.assertEqual(len(subs), 2)
        self.assertEqual((subs[0].window_label, subs[0].topology_checked), ("W2", False))
        self.assertAlmostEqual(subs[0].cycle_seconds, 80.0)
        self.assertEqual((subs[1].window_label, subs[1].topology_checked), ("W1", True))
        self.assertAlmostEqual(subs[1].cycle_seconds, 100.5)

        # Advance 2.0 s: Auto-DL starts new tasks on W1 and W2 without touching W3 or W4
        w3_id = self.t.open_task_for(w3).id
        self.clock.advance(2.0)
        self.t.tick(True, w3, l3)
        self.assertEqual(self.t.open_task_for(w1).source, "auto")
        self.assertEqual(self.t.open_task_for(w2).source, "auto")
        self.assertEqual(self.t.open_task_for(w3).id, w3_id)

    def test_undo_across_windows_restores_submitted_window_task(self):
        (w1, l1), (w2, l2), _, _ = self.wins
        t1 = self.t.new_task("hotkey", w1, l1)
        self.clock.advance(15)
        t2 = self.t.new_task("hotkey", w2, l2)
        self.clock.advance(45)

        # Submit W2, let Auto-DL create follow-up task on W2, then focus W1 (or tracker UI)
        self.t.on_input(hotkey(Hotkey.SUBMIT_MAP), True, w2, l2)
        self.clock.advance(2.0)
        self.t.tick(False)  # user clicked tracker floating bar -> unfocused
        self.assertEqual(self.t.open_task_for(w2).source, "auto")

        # Clicking Undo Last on the bar reopens W2's original task and leaves W1 intact
        undone = self.t.undo_last_submission()
        self.assertIsNotNone(undone)
        self.assertEqual(self.t.open_task_for(w2).id, t2.id)
        self.assertEqual(self.t.open_task_for(w1).id, t1.id)
        self.assertEqual(self.t.day_metrics(DAY).net_maps, 0)

    def test_switching_between_ginger_windows_keeps_active_state_continuous(self):
        (w1, l1), (w2, l2), (w3, l3), _ = self.wins
        self.t.on_input(KEY, True, w1, l1)
        self.clock.advance(30)
        self.t.on_input(DRAG, True, w2, l2)
        self.clock.advance(30)
        self.t.on_input(KEY, True, w3, l3)
        self.clock.advance(20)
        # Switch to non-Ginger app (Explorer/Browser) for 40 s
        self.t.tick(False)
        self.assertIs(self.t.state, TimerState.UNFOCUSED)
        self.clock.advance(40)
        self.t.tick(False)

        m = self.t.day_metrics(DAY)
        self.assertAlmostEqual(m.active_s, 80.0)
        self.assertAlmostEqual(m.unfocused_s, 40.0)

    def test_pruning_closed_ginger_window_closes_only_that_window_task(self):
        (w1, l1), (w2, l2), _, _ = self.wins
        t1 = self.t.new_task("hotkey", w1, l1)
        t2 = self.t.new_task("hotkey", w2, l2)
        self.t.prune_closed_windows([w1])  # W2 was closed
        self.assertIsNone(self.t.open_task_for(w2))
        self.assertEqual(self.env.storage.get_task(t2.id).status, "replaced")
        self.assertEqual(self.t.open_task_for(w1).id, t1.id)


class ShiftSummaryAndUiSmokeTests(unittest.TestCase):
    def test_fmt_hms_and_shift_summary(self):
        self.assertEqual(fmt_hms(0), "00:00:00")
        self.assertEqual(fmt_hms(3661), "01:01:01")
        m = compute_daily_metrics(
            "2026-12-08",
            {Bucket.ACTIVE: 7200, Bucket.IDLE: 300, Bucket.PAUSED: 120, Bucket.UNFOCUSED: 600},
            [],
            target_hours=6.5,
        )
        text = format_shift_summary(m)
        self.assertIn("Ginger 2025 Shift Summary (2026-12-08)", text)
        self.assertIn("02:00:00 / 06:30:00", text)
        self.assertIn("04:30:00 remaining", text)
        self.assertIn("Maps Submitted : 0", text)

    def test_minimal_dark_ui_and_drawer_lifecycle(self):
        from ginger_tracker.app import TrackerApp

        env = TrackerEnv()
        try:
            env.tracker.start(focused=False)
            app = TrackerApp(env.tracker, env.paths, use_hooks=False)
            try:
                app.refresh(schedule=False)
                self.assertFalse(app.details_open)
                # Expand Details drawer and refresh
                app._toggle_details()
                self.assertTrue(app.details_open)
                # Test inline settings update, window filter test, rework, and shift summary copy
                app.target_hours_var.set("6.5")
                app.idle_entry_var.set("2.5")
                app._save_inline_settings()
                self.assertAlmostEqual(env.tracker.settings.target_hours, 6.5)
                self.assertAlmostEqual(env.tracker.settings.idle_timeout_s, 150.0)
                app._test_window_filter()
                app._copy_shift_summary()
                clip = app.root.clipboard_get()
                self.assertIn("Ginger 2025 Shift Summary", clip)
                # Collapse drawer
                app._toggle_details()
                self.assertFalse(app.details_open)
            finally:
                app.on_close()
        finally:
            env.cleanup()


if __name__ == "__main__":
    unittest.main()
