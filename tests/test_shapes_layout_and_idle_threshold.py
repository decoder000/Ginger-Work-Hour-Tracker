import gc
import tkinter as tk
import unittest

from ginger_tracker.app import TAB_PREFERENCES, TAB_SESSION, ChevronToggle, TrackerApp
from ginger_tracker.config import DEFAULT_WINDOW_SHAPE, VALID_SHAPES, Settings
from ginger_tracker.input_rules import Classified
from ginger_tracker.state_machine import Bucket, TimerStateMachine
from ginger_tracker.ui_icons import render_icon_png_bytes

from .helpers import DAY, FakeClock, TrackerEnv

KEY = Classified(True, "key_press")
HOVER = Classified(False, "hover")


def _collect_widget_texts(widget: tk.Misc) -> list[str]:
    texts: list[str] = []
    try:
        txt = str(widget.cget("text") or "").strip()
        if txt:
            texts.append(txt)
    except Exception:
        pass
    for child in widget.winfo_children():
        texts.extend(_collect_widget_texts(child))
    return texts


class WindowShapeAndFrontPageOrganizationTests(unittest.TestCase):
    def test_window_shape_settings_validation_and_persistence(self) -> None:
        s = Settings()
        self.assertEqual(s.window_shape, DEFAULT_WINDOW_SHAPE)
        self.assertEqual(s.window_shape, "rectangle")

        for valid in VALID_SHAPES:
            sv = Settings(window_shape=valid.upper())
            sv.validate()
            self.assertEqual(sv.window_shape, valid)

        s_pill = Settings(window_shape="Pill")
        s_pill.validate()
        self.assertEqual(s_pill.window_shape, "compact")

        s_bad = Settings(window_shape="hexagon")
        s_bad.validate()
        self.assertEqual(s_bad.window_shape, "rectangle")

        for icon_kind in ("settings", "shape"):
            png = render_icon_png_bytes(icon_kind, 18, "#F3F3F3", "#191919")
            self.assertEqual(png[:8], b"\x89PNG\r\n\x1a\n")

    def test_clean_front_view_separation_and_no_author_credit_in_gui(self) -> None:
        env = TrackerEnv()
        try:
            env.tracker.start(focused=False)
            app = TrackerApp(env.tracker, env.paths, use_hooks=False)
            try:
                app.root.update_idletasks()
                # Collapsed front page shows ONLY core essentials; secondary drawer is unmapped
                self.assertFalse(app.details_open)
                self.assertFalse(app.drawer_viewport.winfo_ismapped())
                self.assertFalse(app.prefs_pane.winfo_ismapped())
                self.assertFalse(app.session_pane.winfo_ismapped())

                front_texts = " | ".join(_collect_widget_texts(app.main_bar))
                for secondary_term in (
                    "Target Process",
                    "Daily Target Hours",
                    "Idle (min)",
                    "Test Mode",
                    "Debug Log",
                    "Export CSV",
                    "Reset Session",
                    "Flag Last as Rework",
                    "Topology %",
                ):
                    self.assertNotIn(secondary_term, front_texts)

                # Zero developer credit / author strings anywhere in the entire GUI
                all_texts = " ".join(_collect_widget_texts(app.root)).casefold()
                self.assertNotIn("ridowan", all_texts)
                self.assertNotIn("ahmed", all_texts)
                self.assertNotIn("author", all_texts)
                self.assertNotIn("created by", all_texts)

                # Clicking gear button opens directly to Preferences tab and toggles closed cleanly
                anim_clock = FakeClock(500.0)
                app.anims._clock = anim_clock
                app._open_preferences()
                for _ in range(6):
                    anim_clock.advance(0.05)
                    app.anims.step_all_for_test()
                app.root.update()
                self.assertTrue(app.details_open)
                self.assertEqual(app.active_tab, TAB_PREFERENCES)
                self.assertTrue(app.prefs_pane.winfo_ismapped())

                app._open_preferences()
                for _ in range(6):
                    anim_clock.advance(0.05)
                    app.anims.step_all_for_test()
                app.root.update()
                self.assertFalse(app.details_open)
                self.assertFalse(app.drawer_viewport.winfo_ismapped())
            finally:
                app.on_close()
                gc.collect()
        finally:
            env.cleanup()

    def test_dynamic_shape_switching_responsive_dimensions_and_persistence(self) -> None:
        env = TrackerEnv()
        try:
            env.tracker.start(focused=False)
            anim_clock = FakeClock(1000.0)
            app = TrackerApp(
                env.tracker, env.paths, use_hooks=False, anim_clock=anim_clock
            )
            try:
                app.root.update_idletasks()
                rect_w = app.shell.winfo_reqwidth()
                rect_h = app.shell.winfo_reqheight()
                self.assertEqual(app.window_shape, "rectangle")
                self.assertEqual(app.timer_lbl.cget("font")[1] if isinstance(app.timer_lbl.cget("font"), tuple) else 15, 15)

                # Switch to Square: narrower width, taller square-card front height, larger hero font
                app.set_shape("square")
                app.root.update_idletasks()
                sq_w = app.shell.winfo_reqwidth()
                sq_h = app.shell.winfo_reqheight()
                self.assertEqual(app.window_shape, "square")
                self.assertLess(sq_w, rect_w)
                self.assertGreater(sq_h, rect_h * 2)
                aspect = sq_w / max(1, sq_h)
                self.assertGreater(aspect, 0.80)
                self.assertLess(aspect, 1.45)

                # Expanding drawer in Square mode keeps width steady without clipping
                app._toggle_details(animate=False)
                app._switch_tab(TAB_PREFERENCES, animate=False)
                app.root.update_idletasks()
                self.assertEqual(app.shell.winfo_reqwidth(), sq_w)
                app._switch_tab(TAB_SESSION, animate=False)
                app.root.update_idletasks()
                self.assertEqual(app.shell.winfo_reqwidth(), sq_w)
                app._toggle_details(animate=False)

                # Switch to Compact: narrower and slimmer than Rectangle, icon-only primary buttons
                app.set_shape("compact")
                app.root.update_idletasks()
                cmp_w = app.shell.winfo_reqwidth()
                cmp_h = app.shell.winfo_reqheight()
                self.assertEqual(app.window_shape, "compact")
                self.assertLess(cmp_w, rect_w)
                self.assertLessEqual(cmp_h, rect_h)
                self.assertEqual(app.undo_btn.cget("text"), "")
                self.assertEqual(app.pause_btn.cget("text"), "")
                self.assertTrue(bool(app.undo_btn.cget("image")))
                self.assertTrue(bool(app.pause_btn.cget("image")))

                # Rapid cycling across shapes + Light/Dark theme leaves zero stuck animations
                app.set_theme("light")
                app.cycle_shape()  # compact -> rectangle
                app.cycle_shape()  # rectangle -> square
                app.cycle_shape()  # square -> compact
                self.assertEqual(app.window_shape, "compact")
                self.assertEqual(app.anims.active_count, 0)
                self.assertEqual(env.storage.load_settings().window_shape, "compact")
            finally:
                app.on_close()

            # Re-open from SQLite: persisted "compact" shape restores automatically
            env.reopen()
            env.tracker.start(focused=False)
            app2 = TrackerApp(env.tracker, env.paths, use_hooks=False)
            try:
                self.assertEqual(app2.window_shape, "compact")
            finally:
                app2.on_close()
        finally:
            env.cleanup()

    def test_no_redundant_chevron_balanced_icon_proportions_and_atomic_resize(self) -> None:
        env = TrackerEnv(target_hours=2.0)
        try:
            env.tracker.start(focused=True, window_key="hwnd:1", window_label="W1")
            env.tracker.on_input(KEY, True, "hwnd:1", "W1")
            env.clock.advance(600.0)
            env.tracker.on_input(KEY, True, "hwnd:1", "W1")
            env.tracker.toggle_pause()  # also exercise paused state + non-zero progress during switch

            anim_clock = FakeClock(2000.0)
            app = TrackerApp(
                env.tracker, env.paths, use_hooks=False, anim_clock=anim_clock
            )
            try:
                app.root.update()
                sizes: list[tuple[int, int]] = []
                app.root.bind(
                    "<Configure>",
                    lambda e: sizes.append((e.width, e.height)) if e.widget is app.root else None,
                )

                def _find_chevrons(w: tk.Misc) -> list[tk.Misc]:
                    found = [w] if isinstance(w, ChevronToggle) else []
                    for c in w.winfo_children():
                        found.extend(_find_chevrons(c))
                    return found

                for shape in VALID_SHAPES:
                    if app.window_shape != shape:
                        sizes.clear()
                        app.set_shape(shape)
                        app.root.update()
                        # Single atomic resize: only one unique (width, height) target per switch
                        unique_sizes = list(dict.fromkeys(sizes))
                        self.assertEqual(len(unique_sizes), 1, f"{shape} emitted {unique_sizes}")
                        self.assertEqual(app.anims.active_count, 0)

                    # Redundant dropdown arrow next to settings must NOT exist on the top bar
                    self.assertIsNone(app.details_toggle)
                    self.assertEqual(_find_chevrons(app.main_bar), [])

                    # No duplicate "Settings" or "Shape" visible text on front bar
                    front_texts = _collect_widget_texts(app.main_bar)
                    self.assertNotIn("Settings", front_texts)
                    self.assertNotIn("Shape", front_texts)
                    self.assertEqual(app.shape_btn.cget("text"), "")
                    self.assertEqual(app.prefs_btn.cget("text"), "")

                    # Unified control height & evenly proportioned icons across Undo, Pause, Auto-DL, Shape, Settings
                    expected_h = 32 if shape == "compact" else 34
                    for ctrl in (
                        app.undo_btn,
                        app.pause_btn,
                        app.autodl_toggle,
                        app.shape_btn,
                        app.prefs_btn,
                    ):
                        self.assertEqual(ctrl.winfo_height(), expected_h, f"{shape} {ctrl}")

                    if shape == "compact":
                        # All 4 icon-only buttons in compact mode match in square size and 17 px icon scale
                        for btn in (app.undo_btn, app.pause_btn, app.shape_btn, app.prefs_btn):
                            self.assertEqual(btn.winfo_width(), 32)
                            self.assertEqual(btn.winfo_height(), 32)
                            self.assertGreaterEqual(btn.image.width(), 17)
                            self.assertGreaterEqual(btn.image.height(), 17)
                            self.assertTrue(bool(btn.tooltip_text))
                    else:
                        for btn in (app.shape_btn, app.prefs_btn):
                            self.assertGreaterEqual(btn.winfo_width(), 34)
                            self.assertGreaterEqual(btn.winfo_height(), 34)
                            self.assertGreaterEqual(btn.image.width(), 18)
                            self.assertGreaterEqual(btn.image.height(), 18)
                            self.assertTrue(bool(btn.tooltip_text))
                        for btn in (app.undo_btn, app.pause_btn):
                            self.assertGreaterEqual(btn.image.width(), 16)
                            self.assertGreaterEqual(btn.image.height(), 16)

                    for btn in (app.shape_btn, app.prefs_btn):
                        btn._tooltip.show()
                        self.assertIsNotNone(btn._tooltip._tip)
                        btn._tooltip.hide()
                        self.assertIsNone(btn._tooltip._tip)

                # Verify Test Mode long status text ("Paused · Test" / "Unfocused · Test") never clips
                app.set_shape("rectangle")
                app.set_test_mode(True)
                app.refresh(schedule=False)
                app.root.update()
                self.assertGreaterEqual(
                    app.status_lbl.winfo_width(), app.status_lbl.winfo_reqwidth()
                )
                app.set_test_mode(False)

                # Also verify zero-lag instant drawer toggle & single atomic resize when open
                app._open_preferences()
                self.assertTrue(app.details_open)
                self.assertEqual(app.anims.active_count, 0)
                app.root.update()
                sizes.clear()
                app.cycle_shape()
                app.root.update()
                self.assertEqual(len(list(dict.fromkeys(sizes))), 1)
                self.assertEqual(app.anims.active_count, 0)
            finally:
                app.on_close()
                gc.collect()
        finally:
            env.cleanup()


class IdleThresholdAccuracyTests(unittest.TestCase):
    def test_39_seconds_with_3_min_idle_setting_never_shows_39s_idle(self) -> None:
        env = TrackerEnv(idle_timeout_s=180.0)  # Idle (min) = 3
        try:
            t = env.tracker
            clock = env.clock
            t.start(focused=True, window_key="hwnd:1", window_label="W1")

            app = TrackerApp(t, env.paths, use_hooks=False)
            try:
                # While focused below the 3 min threshold, status shows "Focused" (never premature "Idle")
                app.refresh(schedule=False)
                self.assertEqual(app.status_lbl.cget("text"), "Focused")

                # User focuses Ginger and hovers / reads for 39 seconds (< 180 s threshold),
                # then clicks Ginger Tracker (unfocused) to check Session stats.
                for _ in range(39):
                    clock.advance(1.0)
                    t.on_input(HOVER, focused=True, window_key="hwnd:1", window_label="W1")
                    t.tick(focused=True, window_key="hwnd:1", window_label="W1")

                app.refresh(schedule=False)
                self.assertEqual(app.status_lbl.cget("text"), "Focused")

                t.tick(focused=False)
                m_39 = t.day_metrics(DAY)
                self.assertAlmostEqual(m_39.idle_s, 0.0)
                self.assertAlmostEqual(m_39.active_s, 0.0)
                self.assertAlmostEqual(m_39.unfocused_s, 39.0)

                app._toggle_details(animate=False)
                app.refresh(schedule=False)
                # Idle / Unfocused displays 00:00:00 / 00:00:39, NEVER 00:00:39 Idle!
                self.assertEqual(app.d_vars["idle_unfocused"].get(), "00:00:00 / 00:00:39")
                self.assertIn("Idle >=3m", app.d_vars["paused_sub"].get())

                # Unsaved edits to Idle (min) reset to persisted "3" when reopening Preferences
                app._toggle_details(animate=False)
                app.idle_entry_var.set("99")
                app._open_preferences()
                self.assertEqual(app.idle_entry_var.get(), "3")

                # Refocus Ginger, perform a real action, then sit inactive for 39 s (< 180 s):
                # still 00:00:00 Idle!
                app._switch_tab(TAB_SESSION, animate=False)
                t.tick(focused=True, window_key="hwnd:1", window_label="W1")
                t.on_input(KEY, focused=True, window_key="hwnd:1", window_label="W1")
                clock.advance(39.0)
                t.tick(focused=True, window_key="hwnd:1", window_label="W1")
                app.refresh(schedule=False)
                self.assertEqual(app.status_lbl.cget("text"), "Active")
                self.assertEqual(app.d_vars["idle"].get(), "00:00:00")

                # Advance past the full 180 s (3 min) threshold since last action (39 + 141 = 180 s):
                # now and ONLY now does status switch to "Idle" and display 00:03:00!
                clock.advance(141.0)
                t.tick(focused=True, window_key="hwnd:1", window_label="W1")
                app.refresh(schedule=False)
                self.assertEqual(app.status_lbl.cget("text"), "Idle")
                self.assertEqual(app.d_vars["idle"].get(), "00:03:00")
            finally:
                app.on_close()
                gc.collect()

            # Legacy crash-recovery snapshot without 'awaiting_action' at 39 s (< 180 s)
            # must also credit Unfocused rather than polluting Idle with 39 s.
            legacy_sm = TimerStateMachine.from_snapshot(
                {
                    "state": "idle",
                    "focused": True,
                    "checkpoint": 1000.0,
                    "last_activity": 1000.0,
                    "idle_timeout_s": 180.0,
                }
            )
            self.assertTrue(legacy_sm.awaiting_action)
            legacy_sm.stop(1039.0)
            self.assertAlmostEqual(legacy_sm.totals[Bucket.IDLE], 0.0)
            self.assertAlmostEqual(legacy_sm.totals[Bucket.UNFOCUSED], 39.0)
        finally:
            env.cleanup()


if __name__ == "__main__":
    unittest.main()
