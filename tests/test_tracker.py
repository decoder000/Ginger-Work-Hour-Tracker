import unittest

from ginger_tracker.backup import create_backup, list_backups, restore_latest_backup
from ginger_tracker.bootstrap import open_storage
from ginger_tracker.input_rules import Classified, Hotkey
from ginger_tracker.state_machine import TimerState

from .helpers import DAY, TrackerEnv

KEY = Classified(True, "key_press")
HOVER = Classified(False, "hover")


def hotkey(h):
    return Classified(True, "key_press", h)


class TrackerTestBase(unittest.TestCase):
    settings = {}

    def setUp(self):
        self.env = TrackerEnv(**self.settings)
        self.t = self.env.tracker
        self.clock = self.env.clock
        self.t.start(focused=True)

    def tearDown(self):
        self.env.cleanup()


class WorkflowTests(TrackerTestBase):
    def test_hover_never_activates_but_keys_do(self):
        self.clock.advance(5)
        self.t.on_input(HOVER, focused=True)
        self.assertIs(self.t.state, TimerState.IDLE)
        self.t.on_input(KEY, focused=True)
        self.assertIs(self.t.state, TimerState.ACTIVE)

    def test_input_while_unfocused_is_ignored_including_hotkeys(self):
        self.t.on_input(hotkey(Hotkey.SUBMIT_MAP), focused=False)
        self.assertIs(self.t.state, TimerState.UNFOCUSED)
        self.assertEqual(self.t.day_metrics(DAY).net_maps, 0)

    def test_submit_records_cycle_and_topology(self):
        self.t.on_input(hotkey(Hotkey.NEW_TASK), True)
        self.clock.advance(60)
        self.t.on_input(hotkey(Hotkey.TOPOLOGY_CHECK), True)
        self.t.on_input(hotkey(Hotkey.TOPOLOGY_CHECK), True)
        self.assertEqual(self.t.current_task.topology_checks, 2)
        self.assertTrue(self.t.current_task.topology_checked)
        self.clock.advance(240)
        res = self.t.submit_map()
        self.assertTrue(res.accepted)
        self.assertAlmostEqual(res.submission.cycle_seconds, 300)
        self.assertTrue(res.submission.topology_checked)
        self.assertIsNone(self.t.current_task)

    def test_submit_debounce(self):
        self.assertTrue(self.t.submit_map().accepted)
        self.clock.advance(0.4)
        self.assertEqual(self.t.submit_map().reason, "debounced")
        self.clock.advance(1.0)
        self.assertFalse(self.t.submit_map().accepted)
        self.clock.advance(0.2)  # 1.6 s after the accepted one
        self.assertTrue(self.t.submit_map().accepted)
        self.assertEqual(self.t.day_metrics(DAY).net_maps, 2)

    def test_manual_mode_waits_for_ctrl_d(self):
        self.t.new_task()
        self.t.submit_map()
        self.clock.advance(10)
        self.t.tick(True)
        self.assertIsNone(self.t.current_task)
        self.t.on_input(hotkey(Hotkey.NEW_TASK), True)
        self.assertIsNotNone(self.t.current_task)

    def test_ctrl_d_replaces_unsubmitted_task(self):
        first = self.t.new_task()
        self.clock.advance(5)
        second = self.t.new_task()
        self.assertEqual(self.env.storage.get_task(first.id).status, "replaced")
        self.assertEqual(self.env.storage.open_task().id, second.id)

    def test_pause_and_resume(self):
        self.t.on_input(KEY, True)
        self.clock.advance(30)
        self.t.pause()
        self.clock.advance(100)
        self.t.tick(True)
        self.t.resume()
        m = self.t.day_metrics(DAY)
        self.assertAlmostEqual(m.active_s, 30)
        self.assertAlmostEqual(m.paused_s, 100)


class AutoDownloadTests(TrackerTestBase):
    settings = {"auto_download": True, "auto_download_delay_s": 1.5}

    def test_auto_start_after_delay(self):
        self.t.new_task()
        self.clock.advance(100)
        self.t.submit_map()
        self.clock.advance(1.0)
        self.t.tick(True)
        self.assertIsNone(self.t.current_task)
        self.clock.advance(0.6)
        self.t.tick(True)
        task = self.t.current_task
        self.assertIsNotNone(task)
        self.assertEqual(task.source, "auto")
        self.assertAlmostEqual(task.started_at, self.clock.t - 0.1)

    def test_ctrl_d_cancels_pending_auto_start(self):
        self.t.submit_map()
        self.t.new_task("hotkey")
        self.clock.advance(5)
        self.t.tick(True)
        self.assertEqual(self.t.current_task.source, "hotkey")

    def test_toggle_off_cancels_pending(self):
        self.t.submit_map()
        self.t.set_auto_download(False)
        self.clock.advance(5)
        self.t.tick(True)
        self.assertIsNone(self.t.current_task)
        self.assertFalse(self.env.storage.load_settings().auto_download)

    def test_undo_discards_untouched_auto_task_and_reopens_original(self):
        original = self.t.new_task()
        self.clock.advance(50)
        self.t.submit_map()
        self.clock.advance(2)
        self.t.tick(True)
        auto = self.t.current_task
        self.assertEqual(auto.source, "auto")
        self.t.undo_last_submission()
        self.assertEqual(self.t.current_task.id, original.id)
        self.assertEqual(self.env.storage.get_task(auto.id).status, "replaced")
        self.assertEqual(self.t.day_metrics(DAY).net_maps, 0)


class CorrectionTests(TrackerTestBase):
    def test_undo_last_submission(self):
        self.t.new_task()
        self.t.submit_map()
        self.clock.advance(2)
        self.t.submit_map()
        self.assertEqual(self.t.day_metrics(DAY).net_maps, 2)
        self.t.undo_last_submission()
        m = self.t.day_metrics(DAY)
        self.assertEqual((m.net_maps, m.undone), (1, 1))
        self.t.undo_last_submission()
        self.assertIsNone(self.t.undo_last_submission())
        self.assertEqual(self.t.day_metrics(DAY).net_maps, 0)

    def test_undo_reopens_task_and_resets_debounce(self):
        task = self.t.new_task()
        self.t.submit_map()
        self.t.undo_last_submission()
        self.assertEqual(self.t.current_task.id, task.id)
        self.clock.advance(0.2)
        self.assertTrue(self.t.submit_map().accepted)  # corrected re-submit allowed

    def test_manual_adjustments(self):
        self.t.adjust(1)
        self.t.adjust(1)
        self.t.adjust(-1)
        m = self.t.day_metrics(DAY)
        self.assertEqual((m.net_maps, m.manual_plus, m.manual_minus), (1, 2, 1))
        with self.assertRaises(ValueError):
            self.t.adjust(5)

    def test_rework_flag_and_note(self):
        self.t.submit_map()
        sub = self.t.flag_rework()
        self.assertTrue(sub.rework)
        sub = self.t.add_note("  returned: missing polygon  ")
        self.assertEqual(sub.note, "returned: missing polygon")
        m = self.t.day_metrics(DAY)
        self.assertEqual((m.net_maps, m.rework, m.accepted_maps), (1, 1, 0))
        self.assertFalse(self.t.flag_rework().rework)  # toggles back

    def test_corrections_with_no_submissions(self):
        self.assertIsNone(self.t.flag_rework())
        self.assertIsNone(self.t.add_note("x"))
        self.assertIsNone(self.t.undo_last_submission())


class PersistenceTests(TrackerTestBase):
    def test_crash_recovery_keeps_time_and_counts(self):
        self.t.on_input(KEY, True)
        self.clock.advance(60)
        self.t.on_input(KEY, True)
        self.t.submit_map()
        self.clock.advance(30)
        self.t.tick(True)
        self.t.flush()                 # last durable heartbeat at +90 s
        self.clock.advance(1000)       # crash; app restarted much later
        self.env.reopen()
        t2 = self.env.tracker
        self.assertEqual(t2.recover_unfinished_sessions(), 1)
        m = t2.day_metrics(DAY)
        self.assertAlmostEqual(m.active_s, 90)  # gap after heartbeat not counted
        self.assertEqual(m.net_maps, 1)
        self.assertEqual(len(self.env.storage.unfinished_sessions()), 0)

    def test_open_task_survives_restart(self):
        task = self.t.new_task()
        self.env.reopen()
        self.assertEqual(self.env.tracker.current_task.id, task.id)

    def test_clean_shutdown_and_backup_snapshots(self):
        self.t.on_input(KEY, True)
        self.clock.advance(20)
        self.t.shutdown()
        self.assertEqual(len(self.env.storage.unfinished_sessions()), 0)
        self.assertGreaterEqual(len(list_backups(self.env.paths.backups)), 2)
        self.assertAlmostEqual(self.t.day_metrics(DAY).active_s, 20)

    def test_backup_rotation(self):
        for _ in range(5):
            create_backup(self.env.storage.conn, self.env.paths.backups, keep=3)
        self.assertEqual(len(list_backups(self.env.paths.backups)), 3)

    def test_corrupt_database_restored_from_backup(self):
        self.t.adjust(1)
        self.t.backup("test")
        self.env.storage.conn.close()
        db = self.env.paths.db_file
        for suffix in ("-wal", "-shm"):
            p = db.with_name(db.name + suffix)
            if p.exists():
                p.unlink()
        db.write_bytes(b"this is not a sqlite database" * 100)
        restored = restore_latest_backup(db, self.env.paths.backups)
        self.assertIsNotNone(restored)
        self.env.storage = open_storage(self.env.paths)
        self.assertEqual(len(self.env.storage.submissions_for_day(DAY)), 1)

    def test_settings_persist(self):
        s = self.t.settings
        s.target_hours = 7.5
        s.idle_timeout_s = 120
        self.t.update_settings(s)
        self.assertAlmostEqual(self.env.storage.load_settings().target_hours, 7.5)
        self.assertEqual(self.t.sm.idle_timeout_s, 120)


if __name__ == "__main__":
    unittest.main()
