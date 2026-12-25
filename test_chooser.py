"""Which workout runs (chooser.py) and capture's idle wait. python3 -m unittest test_chooser"""
import datetime
import unittest

import chooser as C

WED = datetime.date(2030, 1, 2)    # a Wednesday
TUE = datetime.date(2030, 1, 1)    # a Tuesday


class Default(unittest.TestCase):
    def test_wednesday_is_hiit_other_days_jog(self):
        self.assertEqual(C.default_kind(WED), "hiit")
        self.assertEqual(C.default_kind(TUE), "jog")
        for d in range(7):
            day = TUE + datetime.timedelta(days=d)
            self.assertEqual(C.default_kind(day), "hiit" if day.weekday() == 2 else "jog")

    def test_tray_choice_then_config_then_weekday(self):
        self.assertEqual(C.planned_kind(TUE, "hiit"), "hiit")
        self.assertEqual(C.planned_kind(WED, "jog"), "jog")
        self.assertEqual(C.planned_kind(TUE, None, {"workout_today": "hiit"}), "hiit")
        self.assertEqual(C.planned_kind(WED, None, {}), "hiit")

    def test_ready_hint_gives_the_incline_for_each_workout(self):
        self.assertEqual(C.switch_hint("jog"), "To change, set the incline after START\n0 Jog · 3 HIIT · 6 Max test")
        self.assertEqual(C.switch_hint("hiit"), "To change, set the incline after START\n0 HIIT · 3 Jog · 6 Max test")
        self.assertEqual(C.switch_hint("ramp"), "To change, set the incline after START\n0 Max test · 3 Jog · 6 HIIT")

    def test_no_disrespectful_words(self):
        ch = C.Chooser("jog", 0, 0)
        texts = [C.switch_hint("jog"), C.switch_hint("hiit"), C.switch_hint("ramp"), *ch.view(1).values()]
        ch.feed(2, 3.0)
        texts += list(ch.view(3).values())
        for t in texts:
            if isinstance(t, str):
                self.assertNotRegex(t.lower(), r"\b(walk|walking|easy)\b")


def play(ch, trace):
    """Feed (t, incline) readings; -> the workout after each one."""
    return [(ch.feed(t, inc), ch.kind)[1] for t, inc in trace]


# A made-up trace of the incline the console reports while the wheel is turned (seconds after START, %): it
# jumps in steps of 0.5 to 1.5 a reading. Up to 4, down to 0.5, up to 5, down to 0. A notch counter would flip
# Jog/HIIT ten times on this.
REAL = [(0.0, 0.0), (1.5, 0.5), (2.0, 1.0), (4.0, 1.5), (6.0, 2.5), (7.0, 3.0), (8.0, 4.0), (10.0, 2.5),
        (10.5, 1.5), (11.0, 0.5), (12.5, 1.0), (13.5, 2.0), (14.5, 3.0), (15.5, 4.0), (17.0, 5.0),
        (18.0, 1.0), (19.0, 0.0)]


class Window(unittest.TestCase):
    def test_closes_after_12_s_untouched_with_the_planned_workout(self):
        for kind in ("jog", "hiit", "ramp"):
            ch = C.Chooser(kind, 100.0, 0.0)
            for t in range(100, 112):
                self.assertFalse(ch.feed(float(t), 0.0))
            self.assertTrue(ch.is_open(111.9))
            self.assertFalse(ch.is_open(112.0))
            self.assertEqual(ch.kind, kind)

    def test_the_level_picks_the_workout_from_every_start(self):
        want = {"jog": ["jog", "hiit", "ramp"], "hiit": ["hiit", "jog", "ramp"], "ramp": ["ramp", "jog", "hiit"]}
        for first, order in want.items():
            for inc in [x / 2 for x in range(0, 31)]:            # every half percent from 0 to 15
                ch = C.Chooser(first, 0.0, 0.0)
                ch.feed(1.0, inc)
                zone = 0 if inc < 1.5 else 1 if inc < 4.5 else 2
                self.assertEqual(ch.kind, order[zone], (first, inc))

    def test_up_moves_on_and_down_moves_back(self):
        ch = C.Chooser("jog", 0.0, 0.0)
        self.assertEqual(play(ch, [(1, 3.0), (2, 6.0), (3, 3.0), (4, 0.0), (5, 6.0), (6, 0.0)]),
                         ["hiit", "ramp", "hiit", "jog", "ramp", "jog"])
        ch = C.Chooser("ramp", 0.0, 0.0)
        self.assertEqual(play(ch, [(1, 3.0), (2, 6.0), (3, 0.0)]), ["jog", "hiit", "ramp"])   # back to the Max test

    def test_one_half_percent_notch_does_not_change_it(self):
        ch = C.Chooser("jog", 0.0, 0.0)
        self.assertEqual(play(ch, [(1, 0.5), (2, 1.0), (3, 0.5), (4, 0.0)]), ["jog"] * 4)
        ch = C.Chooser("jog", 0.0, 0.0)
        self.assertEqual(play(ch, [(1, 2.5), (2, 3.5), (3, 3.0), (4, 2.0), (5, 4.0)]), ["hiit"] * 5)   # around 3: steady

    def test_the_wheel_trace_follows_the_level_without_flipping(self):
        ch = C.Chooser("jog", 0.0, 0.0)
        kinds = play(ch, REAL)
        want = ["jog" if inc < 1.5 else "hiit" if inc < 4.5 else "ramp" for _, inc in REAL]
        self.assertEqual(kinds, want)
        self.assertEqual(ch.kind, "jog")                         # it ended at 0: Jog
        self.assertEqual(ch.switches, 5)                         # hiit, jog, hiit, ramp, jog: each a level change
        ch = C.Chooser("jog", 0.0, 0.0)
        play(ch, REAL[:15])                                      # had it stopped at 5: the Max test
        self.assertEqual(ch.kind, "ramp")
        ch = C.Chooser("jog", 0.0, 0.0)
        play(ch, REAL[:7])                                       # had it stopped at 4: HIIT
        self.assertEqual(ch.kind, "hiit")

    def test_every_turn_of_the_wheel_gives_8_s_more(self):
        ch = C.Chooser("jog", 0.0, 0.0)
        ch.feed(11.0, 0.5)                                       # a turn that changes nothing still holds it open
        self.assertTrue(ch.is_open(18.9))
        self.assertFalse(ch.is_open(19.0))
        ch.feed(18.0, 3.0)
        self.assertEqual(ch.kind, "hiit")
        self.assertTrue(ch.is_open(25.9))
        self.assertFalse(ch.is_open(26.0))

    def test_a_steady_incline_does_not_hold_it_open(self):
        ch = C.Chooser("jog", 0.0, 0.0)
        ch.feed(1.0, 6.0)
        for t in range(2, 9):
            ch.feed(float(t), 6.0)
        self.assertFalse(ch.is_open(9.0 + 3))                    # 12 s window, or 8 s after the last turn
        self.assertEqual(ch.kind, "ramp")

    def test_capped_at_60_s(self):
        ch = C.Chooser("jog", 0.0, 0.0)
        for t in range(0, 90, 5):
            ch.feed(float(t), (t // 5) % 2 * 3.0)
        self.assertFalse(ch.is_open(60.0))

    def test_no_change_after_it_closed(self):
        ch = C.Chooser("jog", 0.0, 0.0)
        self.assertFalse(ch.feed(13.0, 6.0))
        self.assertEqual(ch.kind, "jog")

    def test_a_missing_reading_is_ignored(self):
        ch = C.Chooser("hiit", 0.0, 0.0)
        self.assertFalse(ch.feed(1.0, None))
        self.assertEqual(ch.kind, "hiit")

    def test_started_above_zero_counts_from_there_and_from_the_lowest(self):
        ch = C.Chooser("jog", 0.0, 2.0)                          # belt started with 2 % still on
        self.assertEqual(play(ch, [(1, 2.0), (2, 5.0), (3, 8.0)]), ["jog", "hiit", "ramp"])
        self.assertIn("2 Jog · 5 HIIT · 8 Max test", ch.view(3.0)["hint"])
        ch = C.Chooser("jog", 0.0, 2.0)
        self.assertEqual(play(ch, [(1, 0.0), (2, 3.0)]), ["jog", "hiit"])   # came down to 0 first
        self.assertIn("0 Jog · 3 HIIT · 6 Max test", ch.view(3.0)["hint"])

    def test_screen_text(self):
        ch = C.Chooser("jog", 0.0, 0.0)
        v = ch.view(2.0)
        self.assertEqual((v["name"], v["line"], v["hint"]), ("Jog", "Starting in 10", "Incline: 0 Jog · 3 HIIT · 6 Max test"))
        ch.feed(3.0, 6.0)
        v = ch.view(4.0)
        self.assertEqual((v["kind"], v["name"], v["line"]), ("ramp", "Max test", "Starting in 8"))
        self.assertEqual(v["hint"], "Incline: 0 Jog · 3 HIIT · 6 Max test")


class CoachAfterWindow(unittest.TestCase):
    """The coach starts with the gesture's incline still on the belt: its warm-up puts it back
    to 0 with the countdown and must not read the gesture as the runner taking over."""

    def run_coach(self, cls, kind):
        import test_coach
        if cls is None:
            from coach import EasyCoach as cls
        c = cls(test_coach.CFG, 0.0) if kind == "jog" else cls(test_coach.CFG, 0.0, state={"sessions": 3})
        mph, inc, sent = 0.5, 1.0, []
        for t in range(40):
            for a in c.tick(float(t), mph, inc, True, 100, None, False, 0.5):
                if a[0] == "speed":
                    mph = a[1]; sent.append(a)
                elif a[0] == "incline":
                    inc = a[1]; sent.append(a)
        return c, sent, inc

    def test_jog_flattens_and_stays_in_charge(self):
        c, sent, inc = self.run_coach(None, "jog")
        self.assertEqual(inc, 0.0)
        self.assertIn(("incline", 0.0), sent)
        self.assertEqual(c.mode, "auto")

    def test_hiit_flattens_and_stays_in_charge(self):
        from hiit import HiitCoach
        c, sent, inc = self.run_coach(HiitCoach, "hiit")
        self.assertEqual(inc, 0.0)
        self.assertEqual(c.mode, "auto")


class CaptureIdle(unittest.TestCase):
    """capture_all needs bleak (Windows); check its source instead."""

    def test_idle_is_quiet_not_an_error(self):
        import os, re
        src = open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "capture_all.py")).read()
        self.assertIn("class Idle(Exception):", src)                 # not a NoFTMS: no "NOT recording"
        self.assertTrue(int(re.search(r"IDLE_REFRESH = (\d+)", src).group(1)) >= 30)
        self.assertIn('hook("idle")', src)
        self.assertIn("started but no readings", src)                # only a started belt without data is a fault


if __name__ == "__main__":
    unittest.main()


class LinkDropMidWorkout(unittest.TestCase):
    """A treadmill Bluetooth link that drops for a few seconds mid-climb must not tear the coach down:
    the reconnect (same recording) would run the chooser's 12-s countdown and a fresh warm-up (4.0 mph,
    incline 0) on a moving belt."""

    CLIMB = {"speed_kmh": 3.2, "incline_pct": 15.0, "elapsed_s": 1700, "moved": True}   # last reading before the drop

    def test_a_drop_with_the_belt_moving_holds_the_workout(self):
        self.assertTrue(C.link_drop_hold(dict(self.CLIMB), True))
        self.assertTrue(C.link_drop_hold(dict(self.CLIMB, belt="running"), True))

    def test_a_stopped_or_switched_off_treadmill_still_ends_it(self):
        self.assertFalse(C.link_drop_hold(dict(self.CLIMB, belt="stopped"), True))   # STOP, then off
        self.assertFalse(C.link_drop_hold(dict(self.CLIMB, belt="paused"), True))
        self.assertFalse(C.link_drop_hold(dict(self.CLIMB, speed_kmh=0.0), True))
        self.assertFalse(C.link_drop_hold(None, True))     # the recording ended (unseen for the grace)
        self.assertFalse(C.link_drop_hold({}, True))        # connected, never started
        self.assertFalse(C.link_drop_hold(dict(self.CLIMB), False))   # link up: nothing to hold

    def test_the_coach_carries_on_through_the_gap(self):
        """The kept coach after 21 s with no ticks: still on its phase, no warm-up speed or flat incline."""
        from coach import EasyCoach
        from test_coach import CFG
        c = EasyCoach(CFG, 0.0, threshold=140)
        t, mph, inc = 0.0, 0.5, 0.0
        while t < 1500:
            for a in c.tick(t, mph, inc, True, 135, None, False, 0.5, None, None, None, 0.0, lost_s=None, hr5=135):
                if a[0] == "speed":
                    mph = a[1]
                elif a[0] == "incline":
                    inc = a[1]
            t += 1
        phase, before = c.phase, (mph, inc)
        self.assertNotEqual(phase, "warmup")
        t += 21   # the drop: no ticks at all
        acts = []
        for _ in range(60):
            acts += c.tick(t, mph, inc, True, 135, None, False, 0.5, None, None, None, 0.0, lost_s=None, hr5=135)
            t += 1
        self.assertNotEqual(c.phase, "warmup")
        self.assertNotIn(("incline", 0.0), [a for a in acts if a[0] == "incline"] if before[1] else [])
        for a in acts:
            if a[0] == "speed":
                self.assertLess(abs(a[1] - before[0]), 0.6, (before, acts))
