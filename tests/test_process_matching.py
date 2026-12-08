import os
import sys
import unittest

from ginger_tracker.config import DEFAULT_PROCESS_NAME, Settings
from ginger_tracker.focus import exe_matches, window_matches
from ginger_tracker.input_rules import Classified, Hotkey
from ginger_tracker.state_machine import TimerState
from ginger_tracker.win32_input import (
    ForegroundDetector,
    RawWindowRecord,
    _toolhelp_exe_for_pid,
    _Win32WindowBackend,
)

from .helpers import DAY, TrackerEnv

KEY = Classified(True, "key_press")
DRAG = Classified(True, "drag")
WHEEL = Classified(True, "wheel")
HOVER = Classified(False, "hover")


def hk(h: Hotkey) -> Classified:
    return Classified(True, "key_press", h)


class FakeDesktopBackend:
    """In-memory desktop window table simulating multiple processes & HWNDs."""

    def __init__(self, windows: list[RawWindowRecord], fg_hwnd: int = 0) -> None:
        self.windows: dict[int, RawWindowRecord] = {w.hwnd: w for w in windows}
        self.fg_hwnd = fg_hwnd

    def foreground_hwnd(self) -> int:
        return self.fg_hwnd

    def read_window(self, hwnd: int) -> RawWindowRecord | None:
        return self.windows.get(hwnd)

    def list_visible_windows(self) -> list[RawWindowRecord]:
        return [w for w in self.windows.values() if w.visible]


class GingerProcessMatchingTests(unittest.TestCase):
    def test_default_settings_target_ginger_2025_exe_not_title(self):
        s = Settings()
        self.assertEqual(DEFAULT_PROCESS_NAME, "ginger-2025.exe")
        self.assertEqual(s.process_names, ["ginger-2025.exe"])
        self.assertEqual(s.window_title_patterns, [])

        # Clearing both lists during validation falls back to ginger-2025.exe
        s_empty = Settings(process_names=[], window_title_patterns=[])
        s_empty.validate()
        self.assertEqual(s_empty.process_names, ["ginger-2025.exe"])

    def test_case_insensitive_ginger_2025_exe_matching_regardless_of_title(self):
        procs = ["ginger-2025.exe"]
        titles: list[str] = []

        for path, win_title in [
            (r"C:\Program Files\Ginger\ginger-2025.exe", ""),
            (r"D:\Tools\Ginger2025\GINGER-2025.EXE", "Task #48912 - Map View"),
            ("/opt/ginger/Ginger-2025.exe", "Untitled"),
            ("ginger-2025.exe", "Polygon Vertex Editor"),
        ]:
            self.assertTrue(exe_matches(path, procs), path)
            self.assertTrue(window_matches(win_title, path, titles, procs), path)

        # Decoy browser with "Ginger 2025" in title does NOT match when title_patterns is empty
        self.assertFalse(
            window_matches(
                "Ginger 2025 Wiki - Google Chrome",
                r"C:\Program Files\Google\Chrome\Application\chrome.exe",
                titles,
                procs,
            )
        )

        # Unrelated executables with partial overlap do NOT match
        for non_match in [
            r"C:\Program Files\Ginger\ginger-2025-updater.exe",
            r"C:\Program Files\GingerTracker\GingerTracker.exe",
            r"C:\Windows\notepad.exe",
        ]:
            self.assertFalse(exe_matches(non_match, procs), non_match)

        # Optional title or process override works when configured
        self.assertTrue(
            window_matches("Untitled - Notepad", r"C:\Windows\notepad.exe", ["Notepad"], procs)
        )
        self.assertTrue(
            window_matches("Any Title", r"C:\Windows\notepad.exe", [], ["ginger-2025.exe", "notepad.exe"])
        )

    def test_five_concurrent_ginger_2025_exe_windows_and_subdialog_focus(self):
        ginger_exe_a = r"C:\Program Files\Ginger\ginger-2025.exe"
        ginger_exe_b = r"C:\Users\Mapper\Apps\GINGER-2025.EXE"
        chrome_exe = r"C:\Program Files\Google\Chrome\Application\chrome.exe"

        records = [
            # 5 concurrent ginger-2025.exe windows with arbitrary / blank titles
            RawWindowRecord(hwnd=0x201, pid=4001, title="Tile 901", exe_path=ginger_exe_a),
            RawWindowRecord(hwnd=0x202, pid=4002, title="", exe_path=ginger_exe_a),
            RawWindowRecord(hwnd=0x203, pid=4003, title="Map Workspace", exe_path=ginger_exe_b),
            RawWindowRecord(hwnd=0x204, pid=4004, title="Editor #4", exe_path=ginger_exe_b),
            RawWindowRecord(hwnd=0x205, pid=4005, title="Editor #5", exe_path=ginger_exe_a),
            # Child modal dialog owned by 0x202 (W2)
            RawWindowRecord(
                hwnd=0x299, pid=4002, title="Topology Result", exe_path=ginger_exe_a, owner_hwnd=0x202
            ),
            # Floating tool window owned by ginger-2025.exe (should not create a W6 slot)
            RawWindowRecord(
                hwnd=0x2AA, pid=4001, title="", exe_path=ginger_exe_a, is_tool_window=True
            ),
            # Browser window mentioning "Ginger 2025" in title (must NOT match!)
            RawWindowRecord(
                hwnd=0x300, pid=8888, title="Ginger 2025 Guidelines - Chrome", exe_path=chrome_exe
            ),
        ]
        backend = FakeDesktopBackend(records, fg_hwnd=0x201)
        det = ForegroundDetector(backend=backend)  # uses default process_names=["ginger-2025.exe"]

        matches = det.scan_matching_windows()
        self.assertEqual(len(matches), 5)
        self.assertEqual([m.window_label for m in matches], ["W1", "W2", "W3", "W4", "W5"])
        self.assertEqual([m.hwnd for m in matches], [0x201, 0x202, 0x203, 0x204, 0x205])

        env = TrackerEnv()
        try:
            t = env.tracker
            clock = env.clock
            snap = det.poll()
            self.assertTrue(snap.focused)
            self.assertEqual(snap.window_label, "W1")
            t.start(snap.focused, window_key=snap.window_key, window_label=snap.window_label)

            # Start tasks in W1 and W2 (note W2 has an empty window title!)
            for hwnd in (0x201, 0x202):
                backend.fg_hwnd = hwnd
                det.invalidate_cache()
                s = det.poll()
                t.on_input(hk(Hotkey.NEW_TASK), s.focused, s.window_key, s.window_label)
                clock.advance(20)

            # Focus W2's owned child dialog (0x299): resolves to W2 so Ctrl+T marks W2's task!
            backend.fg_hwnd = 0x299
            det.invalidate_cache()
            s_dlg = det.poll()
            self.assertTrue(s_dlg.focused)
            self.assertEqual(s_dlg.window_label, "W2")
            t.on_input(hk(Hotkey.TOPOLOGY_CHECK), s_dlg.focused, s_dlg.window_key, s_dlg.window_label)
            self.assertTrue(t.open_task_for(s_dlg.window_key).topology_checked)

            # Focus decoy Chrome window ("Ginger 2025 Guidelines"): must be UNFOCUSED
            backend.fg_hwnd = 0x300
            det.invalidate_cache()
            s_chrome = det.poll()
            self.assertFalse(s_chrome.focused)
            t.tick(s_chrome.focused)
            self.assertIs(t.state, TimerState.UNFOCUSED)
            t.on_input(hk(Hotkey.SUBMIT_MAP), s_chrome.focused)
            self.assertEqual(t.day_metrics(DAY).net_maps, 0)

            # Switch back to W2 (0x202): hover ignored, drag + Ctrl+A submits W2 (+1, debounced)
            backend.fg_hwnd = 0x202
            det.invalidate_cache()
            s_w2 = det.poll()
            t.tick(s_w2.focused, s_w2.window_key, s_w2.window_label)
            t.on_input(HOVER, s_w2.focused, s_w2.window_key, s_w2.window_label)
            self.assertIs(t.state, TimerState.IDLE)
            t.on_input(DRAG, s_w2.focused, s_w2.window_key, s_w2.window_label)
            self.assertIs(t.state, TimerState.ACTIVE)
            clock.advance(30)
            t.on_input(WHEEL, s_w2.focused, s_w2.window_key, s_w2.window_label)
            t.on_input(hk(Hotkey.SUBMIT_MAP), s_w2.focused, s_w2.window_key, s_w2.window_label)
            clock.advance(0.4)
            t.on_input(hk(Hotkey.SUBMIT_MAP), s_w2.focused, s_w2.window_key, s_w2.window_label)  # debounced

            subs = env.storage.submissions_for_day(DAY)
            self.assertEqual(len(subs), 1)
            self.assertEqual(subs[0].window_label, "W2")
            self.assertTrue(subs[0].topology_checked)
            self.assertAlmostEqual(subs[0].cycle_seconds, 50.0)
        finally:
            env.cleanup()

    @unittest.skipUnless(sys.platform == "win32", "Win32 process query test")
    def test_live_win32_pid_executable_query_and_ui_defaults(self):
        from ginger_tracker.app import TrackerApp

        own_pid = os.getpid()
        win_backend = _Win32WindowBackend(own_pid=0, sandbox_hwnds=set())
        queried = win_backend.exe_for_pid(own_pid)
        toolhelp = _toolhelp_exe_for_pid(own_pid)
        self.assertTrue(queried.casefold().endswith(".exe"), queried)
        self.assertTrue(toolhelp.casefold().endswith(".exe"), toolhelp)

        env = TrackerEnv()
        try:
            env.tracker.start(focused=False)
            app = TrackerApp(env.tracker, env.paths, use_hooks=False)
            try:
                self.assertEqual(app.proc_filter_var.get(), "ginger-2025.exe")
                self.assertEqual(app.title_filter_var.get(), "")
                # Spawning mock sandbox windows matches default ginger-2025.exe filter
                app.set_test_mode(True)
                app._spawn_mock_window()
                app._spawn_mock_window()
                app.root.update()
                matched = app.detector.scan_matching_windows()
                self.assertEqual(len(matched), 2)
                self.assertTrue(all(w.exe_name == "ginger-2025.exe" for w in matched))
            finally:
                app.on_close()
        finally:
            env.cleanup()


if __name__ == "__main__":
    unittest.main()
