"""HIIT day rules (hiit.py). python3 -m unittest test_hiit"""
import unittest

from hiit import HiitCoach
from test_coach import CFG

EASY_THR = 135      # easy target heart 130, warm-up ends at 125


class HSim:
    """Runs the HIIT coach once a second against a belt that obeys at once. heart(sim) -> bpm;
    a1(sim) -> alpha1 window (every 5 s) or None."""

    def __init__(self, state=None, heart=None, a1=None, cfg=None):
        self.t, self.mph, self.inc = 0.0, 0.5, 0.0
        self.c = HiitCoach(cfg or CFG, 0.0, state=state, threshold=EASY_THR)
        self.heart = heart or (lambda s: 120)
        self.a1 = a1 or (lambda s: None)
        self.sent = []

    def run(self, secs, moving=True):
        for _ in range(int(secs)):
            hr = self.heart(self)
            a1 = self.a1(self) if self.t % 5 == 0 else None
            acts = self.c.tick(self.t, self.mph if moving else 0.0, self.inc, moving, hr, a1, a1 is not None,
                               0.5, hr, self.t if a1 is not None else None, 2.0, 0.0)
            for a in acts:
                if a[0] in ("speed", "incline"):
                    self.sent.append((self.t, *a))
                    if a[0] == "speed":
                        self.mph = a[1]
                    else:
                        self.inc = a[1]
            self.t += 1
        return self

    def until(self, phase, limit=4000):
        for _ in range(limit):
            if self.c.phase == phase:
                return self
            self.run(1)
        raise AssertionError(f"never reached {phase}; at {self.c.phase}")


def by_phase(hard=150, low=118):
    """Heart that follows the phase: hard in intervals (after 40 s), still high for the first 40 s
    of a recovery, low otherwise."""
    def f(sim):
        c = sim.c
        if c.phase == "interval":
            return hard if c.belt_s - c.phase_at > 40 else hard - 10
        if c.phase == "recovery" and c.belt_s - c.phase_at <= 40:
            return hard - 5
        return low
    return f


class Plan(unittest.TestCase):
    def test_first_session(self):
        c = HSim().c
        self.assertEqual((round(c.hard), c.n_planned, c.warmup_total), (145, 3, 480))

    def test_second_session_keeps_long_warmup(self):
        c = HSim(state={"sessions": 1}).c
        self.assertEqual((round(c.hard), c.n_planned, c.warmup_total), (150, 4, 480))

    def test_normal_session(self):
        c = HSim(state={"sessions": 5, "target": 140.4, "start_mph": 5.8}).c
        self.assertEqual((round(c.hard), c.n_planned, c.warmup_total, c.next_mph), (140, 4, 300, 5.8))

    def test_warmup_then_pickup_then_interval(self):
        s = HSim(state={"sessions": 5}, heart=by_phase())
        s.run(10)
        self.assertEqual(s.mph, 4.0)                 # warm-up speed
        s.until("pickup")
        self.assertAlmostEqual(s.c.belt_s, 300, delta=2)
        s.run(5)
        self.assertEqual(s.mph, 5.0)
        s.until("interval")
        s.run(5)
        self.assertEqual(s.mph, 6.0)                 # start speed after the countdown
        self.assertEqual(s.c.k, 1)


class Interval(unittest.TestCase):
    def into_interval(self, **kw):
        return HSim(state={"sessions": 5}, **kw).until("interval")

    def test_holds_start_speed_until_heart_near_target(self):
        s = self.into_interval(heart=lambda sim: 140)
        s.run(60)
        self.assertEqual(s.mph, 6.0)

    def test_nudges_once_if_heart_not_up_after_2_min(self):
        s = self.into_interval(heart=lambda sim: 140)
        s.run(125)
        self.assertAlmostEqual(s.mph, 6.3)
        s.run(60)
        self.assertAlmostEqual(s.mph, 6.3)           # once only

    def test_pi_holds_the_target_once_in_range(self):
        s = self.into_interval(heart=lambda sim: 158 if sim.c.belt_s - sim.c.phase_at > 30 else 140)
        s.run(90)
        self.assertLess(s.mph, 6.0)                  # heart over 150: slower
        self.assertAlmostEqual(s.c.rounds[0]["band_s"], 31, delta=1)

    def test_recovery_after_interval_at_walk_speed(self):
        s = self.into_interval(heart=by_phase()).until("recovery")
        s.run(5)
        self.assertEqual(s.mph, 2.0)
        self.assertEqual(s.c.rounds[0]["end_s"] - s.c.rounds[0]["start_s"], 240)

    def test_next_interval_starts_08_above_last_held_speed(self):
        s = self.into_interval(heart=by_phase())
        s.until("recovery")
        end1 = s.c.rounds[0]["end_mph"]
        s.until("interval")
        s.run(5)
        self.assertAlmostEqual(s.c.rounds[1]["start_mph"], end1 + 0.8)   # band in 41 s: no slow-band bonus

    def test_slow_band_adds_02(self):
        s = self.into_interval(heart=by_phase())
        s.run(1)
        s.c.rounds[0]["band_s"] = None
        s.c.in_band = True                           # pretend: never reached in time
        s.until("recovery")
        self.assertAlmostEqual(s.c.next_mph, s.c.rounds[0]["end_mph"] + 0.8 + 0.2)

    def test_second_threshold_moves_the_target(self):
        a1 = lambda sim: 0.4 if sim.c.phase == "interval" else 1.0
        s = self.into_interval(heart=by_phase(hard=146), a1=a1).until("recovery")
        self.assertAlmostEqual(s.c.rounds[0]["vt2_hr"], 146, delta=1)
        self.assertAlmostEqual(s.c.hard, (150 + 146 + 2) / 2, delta=0.6)

    def test_one_low_window_is_not_a_threshold(self):
        a1 = lambda sim: 0.4 if sim.c.phase == "interval" and int(sim.t) % 60 == 0 else 0.9
        s = self.into_interval(heart=by_phase(), a1=a1).until("recovery")
        self.assertIsNone(s.c.rounds[0]["vt2_hr"])
        self.assertEqual(round(s.c.hard), 150)

    def test_console_key_is_the_runners_until_next_phase(self):
        s = self.into_interval(heart=by_phase()).run(60)
        s.mph = 5.0
        s.run(10)
        self.assertEqual(s.c.mode, "manual")
        s.until("recovery")
        self.assertEqual(s.c.mode, "auto")


class Recovery(unittest.TestCase):
    def test_ends_when_heart_and_alpha1_back(self):
        a1 = lambda sim: 0.4 if sim.c.phase == "interval" else (0.9 if sim.c.belt_s - sim.c.phase_at > 70 else 0.6)
        s = HSim(state={"sessions": 5}, heart=by_phase(low=125), a1=a1).until("interval").until("recovery")
        s.until("interval")
        self.assertGreaterEqual(s.c.rounds[0]["recovery_s"], 70)

    def test_heart_still_high_after_5_min_ends_session(self):
        heart = lambda sim: 150 if sim.c.phase == "interval" else (140 if sim.c.phase == "recovery" else 118)
        s = HSim(state={"sessions": 5}, heart=heart).until("interval").until("recovery").until("cooldown")
        self.assertEqual(s.c.rounds[0]["recovery_s"], 300)
        self.assertIn("recovery", s.c.end_reason)
        s.run(4)
        self.assertGreaterEqual(s.mph, 3.5)              # cool-down speed, then the easy coach steers

    def test_recovery_1_5x_the_first_ends_session(self):
        state = {"n": 0}
        def heart(sim):
            c = sim.c
            if c.phase == "interval":
                return 150
            if c.phase == "recovery":
                limit = 60 if c.k == 1 else 100
                return 118 if c.belt_s - c.phase_at > limit else 140
            return 118
        s = HSim(state={"sessions": 5}, heart=heart).until("interval").until("recovery").until("interval")
        s.until("recovery").until("cooldown")
        self.assertIn("recovery took", s.c.end_reason)


class Fatigue(unittest.TestCase):
    def test_speed_drop_rule_is_off_by_default(self):
        s = HSim(state={"sessions": 5}, heart=by_phase()).until("interval").until("recovery").until("interval")
        s.c.rounds[0]["end_mph"] = s.c.next_mph + 0.5   # interval 1 needed more speed: normal drift
        s.until("cooldown")
        self.assertIsNone(s.c.end_reason)
        self.assertEqual(len(s.c.rounds), 4)

    def test_end_speed_drop_rule_when_switched_on(self):
        s = HSim(state={"sessions": 5}, heart=by_phase()).until("interval").until("recovery").until("interval")
        s.c.h["fatigue_drop_mph"] = 0.4
        s.c.rounds[0]["end_mph"] = s.c.next_mph + 0.5   # pretend interval 1 needed much more speed
        s.until("cooldown")
        self.assertIn("same heart rate", s.c.end_reason)
        self.assertEqual(len(s.c.rounds), 2)

    def test_all_intervals_then_cooldown_then_until_stop(self):
        s = HSim(state={"sessions": 5}, heart=by_phase()).until("cooldown")
        self.assertEqual(len(s.c.rounds), 4)
        self.assertIsNone(s.c.end_reason)
        s.run(900)
        self.assertEqual(s.c.phase, "cooldown")       # keeps steering until STOP
        self.assertEqual(s.c.mode, "auto")


class CarryOut(unittest.TestCase):
    def test_progression_when_all_recoveries_quick(self):
        s = HSim(state={"sessions": 5}, heart=by_phase()).until("cooldown")
        out = s.c.carry_out()
        self.assertEqual(out["sessions"], 6)
        self.assertAlmostEqual(out["start_mph"], round(s.c.rounds[0]["end_mph"] + 0.1, 1))
        self.assertNotIn("target", out)               # alpha1 taught it nothing

    def test_learned_target_carried(self):
        a1 = lambda sim: 0.4 if sim.c.phase == "interval" else 1.0
        s = HSim(state={"sessions": 5}, heart=by_phase(hard=150), a1=a1).until("cooldown")
        self.assertIn("target", s.c.carry_out())


class View(unittest.TestCase):
    def test_view_has_what_the_screen_needs(self):
        s = HSim(state={"sessions": 5}, heart=by_phase()).until("interval").run(30)
        v = s.c.view(s.t)
        for k in ("phase", "clock_s", "total_s", "target_hr", "aim_lo", "aim_hi", "timeline", "next",
                  "a1_med", "graph", "interval", "intervals", "hard_target", "easy_target"):
            self.assertIn(k, v)
        self.assertEqual(v["target_hr"], 150)
        self.assertTrue(v["next"].startswith("Recovery in"))
        names = [x[0] for x in v["timeline"]]
        self.assertEqual(names[:3], ["Warm-up", "Int 1", "Rec"])
        self.assertEqual(names[-1], "Cool-down")

    def test_snapshot_restore(self):
        s = HSim(state={"sessions": 5}, heart=by_phase()).until("recovery")
        snap = s.c.snapshot(s.t)
        c2 = HiitCoach(CFG, 0.0, state={"sessions": 5}, threshold=EASY_THR)
        c2.restore(snap, s.t + 10)
        self.assertEqual((c2.phase, c2.k, len(c2.rounds)), ("recovery", 1, 1))


class Simulated(unittest.TestCase):
    def test_simulated_session_adapts(self):
        import sim_coach
        c, tr = sim_coach.hiit_walk(state={"sessions": 3, "target": 148, "start_mph": 5.8})
        self.assertGreaterEqual(len(c.rounds), 3)
        self.assertEqual(c.rounds[1]["start_mph"] >= c.rounds[0]["end_mph"], True)
        hard = [hr for t, hr, mph, ph, tg in tr if ph == "interval"]
        self.assertLess(max(hard), 165)


if __name__ == "__main__":
    unittest.main()


class Link(unittest.TestCase):
    """A missed reply in HIIT is transient too (coach.failed)."""

    def test_missed_reply_does_not_end_driving(self):
        sim = HSim(heart=by_phase()).until("interval")
        sim.run(20)
        sim.c.failed("speed TimeoutError: no reply")      # the belt is already where the coach asked
        self.assertEqual(sim.c.mode, "guidance")
        sim.run(30)
        self.assertEqual(sim.c.mode, "auto")
        n = len(sim.sent)
        sim.until("recovery")
        self.assertGreater(len(sim.sent), n)               # the recovery's speed change still went out
