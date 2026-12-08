import sqlite3
import struct
import unittest
import zlib

from ginger_tracker.app import TAB_PREFERENCES, TAB_SESSION, TrackerApp
from ginger_tracker.backup import list_backups
from ginger_tracker.config import Settings
from ginger_tracker.export import daily_summary_csv
from ginger_tracker.input_rules import Classified, Hotkey
from ginger_tracker.theme import (
    DARK_PALETTE,
    LIGHT_PALETTE,
    _hex_to_colorref,
    get_palette,
)
from ginger_tracker.ui_icons import IconCache, render_icon_png_bytes

from .helpers import DAY, TrackerEnv

KEY = Classified(True, "key_press")


def hk(h: Hotkey) -> Classified:
    return Classified(True, "key_press", h)


class DesignSystemAndTargetHoursTests(unittest.TestCase):
    def test_map_target_removed_and_decimal_target_hours_supported(self):
        s = Settings()
        self.assertFalse(hasattr(s, "daily_target"))
        self.assertFalse(hasattr(s, "daily_target_minutes"))
        self.assertEqual(s.theme, "dark")
        self.assertAlmostEqual(s.target_hours, 6.0)
        self.assertEqual(s.process_names, ["ginger-2025.exe"])

        s_dec = Settings(target_hours=6.5)
        s_dec.validate()
        self.assertAlmostEqual(s_dec.target_hours, 6.5)

        s_off = Settings(theme="NEON", target_hours=-3.0)
        s_off.validate()
        self.assertEqual(s_off.theme, "dark")
        self.assertEqual(s_off.target_hours, 0.0)

    def test_legacy_map_target_rows_purged_from_sqlite_settings(self):
        env = TrackerEnv()
        try:
            with env.storage.transaction() as c:
                c.execute("INSERT INTO settings(key, value) VALUES('daily_target', '40')")
                c.execute("INSERT INTO settings(key, value) VALUES('daily_target_minutes', '360')")
            env.storage.save_settings(Settings(target_hours=6.5))
            keys = {
                r["key"]
                for r in env.storage.conn.execute("SELECT key FROM settings")
            }
            self.assertNotIn("daily_target", keys)
            self.assertNotIn("daily_target_minutes", keys)
            self.assertIn("target_hours", keys)
        finally:
            env.cleanup()

    def test_enterprise_dark_and_light_design_tokens_and_dwm_colorref(self):
        self.assertIs(get_palette("dark"), DARK_PALETTE)
        self.assertIs(get_palette("light"), LIGHT_PALETTE)

        # Dark Theme tokens
        self.assertEqual(DARK_PALETTE.canvas, "#191919")
        self.assertEqual(DARK_PALETTE.elevated, "#222222")
        self.assertEqual(DARK_PALETTE.border, "#2E2E2E")
        self.assertEqual(DARK_PALETTE.text_primary, "#F3F3F3")
        self.assertEqual(DARK_PALETTE.text_secondary, "#8E8E8E")
        self.assertEqual(DARK_PALETTE.accent, "#3B82F6")

        # Light Theme tokens
        self.assertEqual(LIGHT_PALETTE.canvas, "#F9F9FB")
        self.assertEqual(LIGHT_PALETTE.elevated, "#FFFFFF")
        self.assertEqual(LIGHT_PALETTE.border, "#E4E4E7")
        self.assertEqual(LIGHT_PALETTE.text_primary, "#18181B")
        self.assertEqual(LIGHT_PALETTE.text_secondary, "#71717A")
        self.assertEqual(LIGHT_PALETTE.accent, "#2563EB")

        # Win32 COLORREF (0x00BBGGRR) conversion for DWMWA_CAPTION_COLOR
        self.assertEqual(_hex_to_colorref("#191919"), 0x00191919)
        self.assertEqual(_hex_to_colorref("#3B82F6"), 0x00F6823B)

    def test_readable_sans_typography_and_smooth_antialiased_icons(self):
        # Verify analytical SDF icons produce true intermediate anti-aliased edge pixels
        for kind in (
            "dot_solid",
            "dot_hollow",
            "undo",
            "pause",
            "play",
            "checkbox_off",
            "checkbox_on",
            "chevron_down",
            "chevron_up",
            "rework",
            "check",
            "copy",
            "export",
        ):
            png = render_icon_png_bytes(kind, 20, "#F3F3F3", "#191919", fill_hex="#222222")
            self.assertEqual(png[:8], b"\x89PNG\r\n\x1a\n")
            # Decompress IDAT to verify smooth intermediate grayscale/RGB edge blending
            pos = 8
            idat = bytearray()
            while pos < len(png):
                length = struct.unpack(">I", png[pos : pos + 4])[0]
                tag = png[pos + 4 : pos + 8]
                if tag == b"IDAT":
                    idat.extend(png[pos + 8 : pos + 8 + length])
                pos += 12 + length
            raw = zlib.decompress(bytes(idat))
            # Collect unique red-channel intensities (excluding row filter byte 0)
            stride = 1 + 20 * 3
            reds = {
                raw[row * stride + 1 + col * 3]
                for row in range(20)
                for col in range(20)
            }
            # More than 2 intensity levels proves smooth anti-aliased edge coverage
            self.assertGreater(len(reds), 4, f"Icon {kind} lacked smooth anti-aliasing")

        env = TrackerEnv()
        try:
            env.tracker.start(focused=False)
            app = TrackerApp(env.tracker, env.paths, use_hooks=False)
            try:
                ty = app.typo
                # Labels, status, tabs, captions, and text entries use smooth sans-serif
                for role_font in (ty.ui, ty.ui_medium, ty.status_text, ty.caption, ty.entry_sans):
                    self.assertNotIn("consolas", role_font[0].casefold())
                    self.assertNotIn("courier", role_font[0].casefold())
                # Timer and numerical figures use tabular monospace
                for num_font in (ty.timer_hero, ty.num_inline, ty.stat_value, ty.entry_mono):
                    self.assertTrue(
                        any(k in num_font[0].casefold() for k in ("cascadia", "consolas", "lucida")),
                        num_font,
                    )
                # Buttons use vector PhotoImage icons rather than raw fallback dingbat glyphs
                for bad_glyph in ("↺", "❚❚", "▶", "✓", "▾", "▴"):
                    self.assertNotIn(bad_glyph, app.undo_btn.cget("text"))
                    self.assertNotIn(bad_glyph, app.pause_btn.cget("text"))
                self.assertTrue(bool(app.undo_btn.cget("image")))
                self.assertTrue(bool(app.pause_btn.cget("image")))

                # High-DPI IconCache scaling check (1.5x -> 21 px for 14 px logical icon)
                hi_cache = IconCache(dpi_scale=1.5)
                img_hi = hi_cache.get("undo", 14, "#18181B", "#F9F9FB")
                self.assertEqual(img_hi.width(), 21)
            finally:
                app.on_close()
        finally:
            env.cleanup()

    def test_native_window_chrome_segmented_tabs_and_theme_persistence(self):
        env = TrackerEnv(target_hours=6.5)
        try:
            env.tracker.start(focused=True, window_key="hwnd:1", window_label="W1")
            env.tracker.on_input(hk(Hotkey.SUBMIT_MAP), True, "hwnd:1", "W1")

            app = TrackerApp(env.tracker, env.paths, use_hooks=False)
            try:
                app.refresh(schedule=False)
                # Real native Win32 frame (overrideredirect NOT set) + clean title
                self.assertFalse(bool(app.root.overrideredirect()))
                self.assertEqual(app.root.title(), "Ginger Tracker")

                # Front bar displays strictly factual map count ("1"), never "1 / 40"
                self.assertEqual(app.maps_var.get(), "1")
                self.assertNotIn("/", app.maps_var.get())
                self.assertEqual(app.palette.name, "dark")
                self.assertFalse(app.details_open)

                # Expand drawer -> Session tab shows 2x2 grid & decimal target hours (06:30:00)
                app._toggle_details()
                self.assertTrue(app.details_open)
                self.assertEqual(app.active_tab, TAB_SESSION)
                self.assertIn("06:30:00", app.work_goal_left_var.get())
                self.assertIn("00:00:00 / 00:00:00", app.d_vars["idle_unfocused"].get())

                # Switch to Preferences tab, toggle Light Mode, set 7.25 target hours
                app._switch_tab(TAB_PREFERENCES)
                self.assertEqual(app.active_tab, TAB_PREFERENCES)
                app.set_theme("light")
                self.assertEqual(app.palette.name, "light")

                app.target_hours_var.set("7.25")
                app.idle_entry_var.set("4")
                app.autodl_delay_var.set("2.0")
                app.proc_filter_var.set("ginger-2025.exe")
                app._save_preferences()

                saved = env.storage.load_settings()
                self.assertAlmostEqual(saved.target_hours, 7.25)
                self.assertAlmostEqual(saved.idle_timeout_s, 240.0)
                self.assertAlmostEqual(saved.auto_download_delay_s, 2.0)
                self.assertEqual(saved.theme, "light")

                # Setting target_hours = 0 disables target cleanly
                app.target_hours_var.set("0")
                app._save_preferences()
                app._switch_tab(TAB_SESSION)
                self.assertEqual(app.work_goal_right_var.get(), "Target disabled")
            finally:
                app.on_close()

            # Re-open app from disk: Light Mode restores automatically
            env.reopen()
            env.tracker.start(focused=False)
            app2 = TrackerApp(env.tracker, env.paths, use_hooks=False)
            try:
                self.assertEqual(app2.palette.name, "light")
                self.assertEqual(app2.target_hours_var.get(), "0")
                self.assertEqual(app2.proc_filter_var.get(), "ginger-2025.exe")
            finally:
                app2.on_close()
        finally:
            env.cleanup()


class ResetSessionAndWorktimeProgressTests(unittest.TestCase):
    def test_worktime_hours_csv_export_and_two_step_reset_with_backup(self):
        env = TrackerEnv(target_hours=2.0)
        try:
            t = env.tracker
            clock = env.clock
            t.start(focused=True, window_key="hwnd:101", window_label="W1")

            # Accumulate 1 hour active work (50% of 2.0 hr target) and 3 submitted maps
            t.on_input(KEY, True, "hwnd:101", "W1")
            for _ in range(30):
                clock.advance(120.0)
                t.on_input(KEY, True, "hwnd:101", "W1")
            for _ in range(3):
                clock.advance(2.0)
                t.on_input(hk(Hotkey.TOPOLOGY_CHECK), True, "hwnd:101", "W1")
                t.on_input(hk(Hotkey.SUBMIT_MAP), True, "hwnd:101", "W1")

            m_before = t.day_metrics(DAY)
            self.assertEqual(m_before.net_maps, 3)
            self.assertGreater(m_before.work_progress_pct, 50.0)
            self.assertLess(m_before.remaining_hours, 1.0)

            csv_header = daily_summary_csv([m_before]).splitlines()[0]
            self.assertIn("target_hours", csv_header)
            self.assertIn("remaining_hours", csv_header)
            self.assertNotIn(",target,", f",{csv_header},")

            app = TrackerApp(t, env.paths, use_hooks=False)
            try:
                app._toggle_details()
                # Step 1: Arming Reset Session does not erase data yet; Cancel disarms safely
                app._arm_reset_shift()
                self.assertTrue(app.reset_armed)
                self.assertEqual(t.day_metrics(DAY).net_maps, 3)
                app._disarm_reset_shift()
                self.assertFalse(app.reset_armed)
                self.assertEqual(t.day_metrics(DAY).net_maps, 3)

                # Step 2: Arm + Confirm creates a pre_reset SQLite backup and resets today's session
                app._arm_reset_shift()
                app._confirm_reset_shift()
                self.assertFalse(app.reset_armed)

                m_after = t.day_metrics(DAY)
                self.assertEqual(m_after.net_maps, 0)
                self.assertAlmostEqual(m_after.active_s, 0.0)
                self.assertAlmostEqual(m_after.remaining_hours, 2.0)
                self.assertAlmostEqual(m_after.work_progress_pct, 0.0)

                pre_reset_backups = [
                    p for p in list_backups(env.paths.backups) if "pre_reset" in p.name
                ]
                self.assertEqual(len(pre_reset_backups), 1)
                bconn = sqlite3.connect(str(pre_reset_backups[0]))
                try:
                    saved_count = bconn.execute(
                        "SELECT COUNT(*) FROM submissions WHERE day=?", (DAY,)
                    ).fetchone()[0]
                    self.assertEqual(saved_count, 3)
                finally:
                    bconn.close()

                # New work after reset continues tracking cleanly
                clock.advance(10.0)
                t.on_input(KEY, True, "hwnd:101", "W1")
                t.on_input(hk(Hotkey.SUBMIT_MAP), True, "hwnd:101", "W1")
                self.assertEqual(t.day_metrics(DAY).net_maps, 1)
            finally:
                app.on_close()
        finally:
            env.cleanup()


if __name__ == "__main__":
    unittest.main()
