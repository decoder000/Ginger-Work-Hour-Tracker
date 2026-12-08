import types
import unittest

from ginger_tracker.anim import ease_out_cubic, lerp_hex
from ginger_tracker.app import TAB_PREFERENCES, TAB_SESSION, TrackerApp

from .helpers import FakeClock, TrackerEnv


class EasingAndColorLerpTests(unittest.TestCase):
    def test_ease_out_cubic_monotonic_with_no_overshoot(self):
        self.assertEqual(ease_out_cubic(-0.5), 0.0)
        self.assertEqual(ease_out_cubic(0.0), 0.0)
        self.assertAlmostEqual(ease_out_cubic(0.5), 0.875)
        self.assertEqual(ease_out_cubic(1.0), 1.0)
        self.assertEqual(ease_out_cubic(1.5), 1.0)

        prev = 0.0
        for step in range(1, 21):
            val = ease_out_cubic(step / 20.0)
            self.assertGreaterEqual(val, prev)
            self.assertLessEqual(val, 1.0)
            prev = val

    def test_lerp_hex_endpoints_and_midpoint(self):
        self.assertEqual(lerp_hex("#191919", "#252525", 0.0), "#191919")
        self.assertEqual(lerp_hex("#191919", "#252525", 1.0), "#252525")
        self.assertEqual(lerp_hex("#000000", "#204060", 0.5), "#102030")


class UiAnimationLifecycleTests(unittest.TestCase):
    def setUp(self):
        self.env = TrackerEnv()
        self.env.tracker.start(focused=False)
        self.anim_clock = FakeClock(1000.0)
        self.app = TrackerApp(
            self.env.tracker,
            self.env.paths,
            use_hooks=False,
            anim_clock=self.anim_clock,
        )

    def tearDown(self):
        try:
            self.app.on_close()
        finally:
            self.env.cleanup()

    def _advance_anim(self, ms: float, steps: int = 4) -> None:
        dt = (ms / 1000.0) / max(1, steps)
        for _ in range(steps):
            self.anim_clock.advance(dt)
            self.app.anims.step_all_for_test()

    def test_idle_has_zero_active_animation_timers(self):
        self.app.refresh(schedule=False)
        self.assertEqual(self.app.anims.active_count, 0)

    def test_drawer_smooth_expand_midflight_reversal_and_timer_stop(self):
        self.app.root.update_idletasks()
        collapsed_w = self.app.shell.winfo_reqwidth()

        # Start opening Details drawer
        self.app._toggle_details(animate=True)
        self.assertTrue(self.app.details_open)
        self.assertTrue(self.app.anims.is_active("drawer"))

        # Advance 45 ms -> mid-flight fraction smoothly between 0 and 1, steady width
        self._advance_anim(45.0, steps=3)
        mid_frac = self.app._drawer_open_frac
        self.assertGreater(mid_frac, 0.2)
        self.assertLess(mid_frac, 0.98)
        self.app.root.update_idletasks()
        self.assertEqual(self.app.shell.winfo_reqwidth(), collapsed_w)

        # Rapid second click mid-flight reverses smoothly from mid_frac without snapping to 1.0
        self.app._toggle_details(animate=True)
        self.assertFalse(self.app.details_open)
        self.assertTrue(self.app.anims.is_active("drawer"))
        self.assertLessEqual(self.app._drawer_open_frac, mid_frac + 1e-6)

        # Advance past completion -> drawer unmaps and all timers stop completely
        self._advance_anim(220.0, steps=6)
        self.assertEqual(self.app._drawer_open_frac, 0.0)
        self.assertEqual(self.app.anims.active_count, 0)
        self.assertFalse(self.app.drawer_viewport.winfo_ismapped())

        # Full expand to completion -> restores natural pack layout and stops all timers
        self.app._toggle_details(animate=True)
        self._advance_anim(220.0, steps=6)
        self.assertEqual(self.app._drawer_open_frac, 1.0)
        self.assertEqual(self.app.anims.active_count, 0)
        self.assertTrue(self.app.drawer_viewport.pack_propagate())
        self.app.root.update_idletasks()
        self.assertEqual(self.app.shell.winfo_reqwidth(), collapsed_w)

    def test_rapid_tab_switching_supersedes_cleanly_and_keeps_steady_width(self):
        self.app._toggle_details(animate=False)
        self.app.root.update_idletasks()
        w_session = self.app.shell.winfo_reqwidth()

        # Switch Session -> Preferences, then rapidly back -> forth mid-transition
        self.app._switch_tab(TAB_PREFERENCES, animate=True)
        self.assertTrue(self.app.anims.is_active("tab"))
        self._advance_anim(30.0, steps=2)

        self.app._switch_tab(TAB_SESSION, animate=True)
        self._advance_anim(20.0, steps=1)
        self.app._switch_tab(TAB_PREFERENCES, animate=True)

        # Complete transition -> zero active timers, steady horizontal width
        self._advance_anim(200.0, steps=6)
        self.assertEqual(self.app.active_tab, TAB_PREFERENCES)
        self.assertEqual(self.app.anims.active_count, 0)
        self.assertTrue(self.app.tab_host.pack_propagate())
        self.app.root.update_idletasks()
        self.assertEqual(self.app.shell.winfo_reqwidth(), w_session)

    def test_tactile_button_press_and_release_feedback_stops_when_settled(self):
        btn = self.app.undo_btn
        p = self.app.palette
        self.app.root.update_idletasks()

        # Immediate tactile press paint (0 ms lag)
        btn._on_press()
        self.assertEqual(btn.cget("bg"), p.active)

        # Release inside widget fires action immediately and eases back to hover, then stops
        ev = types.SimpleNamespace(x=2, y=2)
        btn._on_release(ev)
        self.assertGreater(self.app.anims.active_count, 0)
        self._advance_anim(150.0, steps=5)
        self.assertEqual(btn.cget("bg"), p.hover)
        self.assertEqual(self.app.anims.active_count, 0)

        # Pointer leave eases back to resting canvas color and stops timer
        btn._on_leave()
        self._advance_anim(120.0, steps=4)
        self.assertEqual(btn.cget("bg"), p.canvas)
        self.assertEqual(self.app.anims.active_count, 0)

    def test_theme_switch_cancels_inflight_animations_without_errors(self):
        self.app._toggle_details(animate=True)
        self._advance_anim(40.0, steps=2)
        self.assertGreater(self.app.anims.active_count, 0)

        # Switching Dark -> Light mid-animation cancels old timers cleanly
        self.app.set_theme("light")
        self.assertEqual(self.app.palette.name, "light")
        self.assertEqual(self.app.anims.active_count, 0)


if __name__ == "__main__":
    unittest.main()
