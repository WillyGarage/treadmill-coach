"""Signal trust (coach.py, hiit.py): a strap that misses every other beat can read a heart rate that is
wildly wrong, and a coach that believed it could speed the belt up fast. An untrusted heart reading freezes
the coach (no heart-driven change either way); the workout's own clock still lowers the speed on time.
python3 -m unittest test_coach_safety"""
import unittest

from coach import EasyCoach, queued_tests
from hiit import HiitCoach
from test_coach import CFG

TARGET_THR = 145      # easy target heart 140 (threshold - 5); warm-up ends at 135


def cfg(**easy):
    return {**CFG, "easy_day": {**CFG["easy_day"], **easy}}


class Rig:
    """Runs a coach once a second against a belt that obeys every command at once. lost is the strap's
    seconds-since-last-lost-beat (None: none yet), a number or a function of the time. Every second is
    recorded in self.log as (t, belt mph, hr15, lost_s)."""

    def __init__(self, coach=None, c=CFG):
        self.t, self.mph, self.inc = 0.0, 0.5, 0.0
        self.c = coach or EasyCoach(c, 0.0, threshold=TARGET_THR)
        self.sent = []
        self.log = []

    def run(self, secs, hr15, lost=None, hr5="same", a1=None):
        for _ in range(int(secs)):
            h15 = hr15(self.t) if callable(hr15) else hr15
            ls = lost(self.t) if callable(lost) else lost
            h5 = h15 if hr5 == "same" else (hr5(self.t) if callable(hr5) else hr5)
            acts = self.c.tick(self.t, self.mph, self.inc, True, h15, None, False, 0.5, None, None, None, 0.0,
                               lost_s=ls, hr5=h5)
            for a in acts:
                if a[0] == "speed":
                    self.sent.append((self.t, a[1]))
                    self.mph = a[1]
                elif a[0] == "incline":
                    self.inc = a[1]
            self.log.append((self.t, self.mph, h15, ls))
            self.t += 1
        return self

    def speeds_after(self, t0):
        return [x[1] for x in self.log if x[0] >= t0]

    def max_rise_in_60(self, t0=0):
        """The biggest rise of the belt speed over any rolling 60 s, counted from time t0 on."""
        worst = 0.0
        for i, (t, m, _, _) in enumerate(self.log):
            if t >= t0:
                lo = min(x[1] for x in self.log[max(0, i - 60):i + 1])
                worst = max(worst, m - lo)
        return worst


def lost_at(t_lost):
    """lost_s for a strap that lost one beat at t_lost and none since."""
    return lambda t: None if t < t_lost else t - t_lost


def jog_at(mph=5.5, prelude=100):
    """A trusted Jog past warm-up, steady at mph with the heart on target (140)."""
    r = Rig()
    r.run(61, 135)                         # warm-up ends at heart 135
    r.run(5, 140)
    ok, _ = r.c.command("speed", mph, r.t)
    assert ok
    r.run(prelude, 140)
    assert r.c.phase == "steady" and r.mph == mph, (r.c.phase, r.mph)
    assert not r.c.untrusted
    return r


class Incident(unittest.TestCase):
    HR15 = [120, 130, 150, 110, 80, 80, 100, 160, 130, 100, 160, 120, 110]   # made-up 5-s evaluations of a bad strap
    HR5 = [150, 90, 170, 70, 60, 150, 170, 90, 170, 60, 170, 70, 150]

    def test_replay_holds_exactly_the_speed_it_had(self):
        r = jog_at(5.5)
        t0 = r.t
        for i, h in enumerate(self.HR15):
            r.run(5, h, lost=0, hr5=self.HR5[i])   # a beat lost every second
        r.run(30, 111, lost=0, hr5=150)
        self.assertEqual(set(r.speeds_after(t0)), {5.5})   # no raise, and no lowering on the high readings either
        self.assertEqual(r.sent[-1][1], 5.5)
        self.assertEqual(r.c.last_reason, "Strap lost a beat 0 s ago: speed held")
        self.assertLess(len(r.c.banner[0]), 50)

    def test_banner_texts(self):
        r = jog_at(5.5)
        r.run(3, 140, lost=7)
        self.assertEqual(r.c.banner[0], "Strap lost a beat 7 s ago: speed held")
        self.assertNotIn("slow", r.c.banner[0].replace("speed", ""))
        r.run(3, None, lost=0)
        self.assertEqual(r.c.banner[0], "No heart reading: speed held")
        self.assertLessEqual(len(r.c.banner[0]), 50)


class Frozen(unittest.TestCase):
    def test_no_raise_and_no_lowering_while_untrusted(self):
        for hr in (110, 165):              # far under the target 140 (would raise), far over it (would lower)
            r = jog_at(5.0)
            t0 = r.t
            r.run(60, hr, lost=3)
            self.assertEqual(set(r.speeds_after(t0)), {5.0}, hr)
            self.assertEqual(r.sent[-1][1], 5.0)

    def test_half_rate_lock_artifacts_reported_clean(self):
        r = jog_at(5.5)
        t0 = r.t
        r.run(180, 76, hr5=76)             # the filter sees nothing wrong: only the half-rate check can
        self.assertTrue(r.c.untrusted)
        self.assertEqual(set(r.speeds_after(t0)), {5.5})

    def test_half_rate_lock_that_lasts_longer_than_the_trusted_minute(self):
        r = jog_at(5.5)
        t0 = r.t
        r.run(600, 76)                     # 10 minutes: still locked, still held
        self.assertEqual(set(r.speeds_after(t0)), {5.5})

    def test_double_rate_held(self):
        r = jog_at(5.0)
        t0 = r.t
        r.run(120, 280)
        self.assertEqual(set(r.speeds_after(t0)), {5.0})

    def test_5s_and_15s_disagree_held(self):
        r = jog_at(5.0)
        t0 = r.t
        r.run(120, 125, hr5=150)           # 15-s says low (speed up), 5-s says 25 higher
        self.assertEqual(set(r.speeds_after(t0)), {5.0})
        self.assertTrue(r.c.untrusted)

    def test_no_reading_is_untrusted(self):
        r = jog_at(5.0)
        r.run(5, None)
        self.assertTrue(r.c.untrusted)

    def test_no_lost_beat_yet_is_trusted(self):
        r = jog_at(5.0)
        r.run(30, 140, lost=None)
        self.assertFalse(r.c.untrusted)

    def test_lost_beat_inside_15_s_untrusted_then_clean_20_s(self):
        r = jog_at(5.0)
        tl = r.t
        r.run(34, 133, lost=lost_at(tl))   # lost_s 0..33: under 15 s bad, then 19 clean seconds
        self.assertTrue(r.c.untrusted)
        r.run(1, 133, lost=lost_at(tl))    # the 20th clean second (lost_s 34)
        self.assertFalse(r.c.untrusted)

    def test_another_lost_beat_restarts_the_clean_clock(self):
        r = jog_at(5.0)
        tl = r.t
        r.run(30, 133, lost=lost_at(tl))
        t2 = r.t
        r.run(1, 133, lost=0)              # a new lost beat
        r.run(33, 133, lost=lambda t: t - t2)
        self.assertTrue(r.c.untrusted)
        r.run(1, 133, lost=lambda t: t - t2)
        self.assertFalse(r.c.untrusted)

    def test_pi_does_not_accumulate_and_resumes_without_a_jump(self):
        r = jog_at(5.0)
        tl = r.t
        r.run(30, 110, lost=lost_at(tl))   # frozen with a heart far under target: a wound-up PI would be at 8+
        self.assertTrue(r.c.untrusted)
        self.assertIsNone(r.c.pi_u)
        self.assertEqual(set(r.speeds_after(tl)), {5.0})
        r.run(5, 110, lost=lost_at(tl))    # trust back at lost_s 35
        self.assertFalse(r.c.untrusted)
        self.assertIsNone(r.c.pi_u)
        t1 = r.t
        r.run(30, 140, lost=lost_at(tl))   # heart on target: steering restarts from 5.0 and has nothing to add
        self.assertEqual(set(r.speeds_after(t1)), {5.0})

    def test_first_step_after_trust_is_at_most_the_pi_step_from_the_belt_speed(self):
        r = jog_at(5.0)
        tl = r.t
        r.run(35, 110, lost=lost_at(tl))
        t1 = r.t
        r.run(30, 110, lost=lost_at(tl))   # a real low heart: steering is back, one step at a time
        prev = 5.0
        for m in r.speeds_after(t1):
            self.assertLessEqual(abs(m - prev), 0.5 + 1e-9)
            prev = m
        self.assertGreater(r.mph, 5.0)

    def test_heart_jump_without_speed_change_is_untrusted(self):
        r = jog_at(5.0)
        t1 = r.t
        r.run(10, lambda t: 140 if t < t1 + 5 else 110)
        self.assertTrue(r.c.untrusted)

    def test_heart_jump_with_matching_speed_change_is_believed(self):
        r = jog_at(4.5)
        r.c.command("hold", None, r.t)               # (no steering: only the speed command moves the belt)
        r.c.command("speed", 5.5, r.t)               # +1.0 mph, and the heart rises 15 with it
        t1 = r.t
        r.run(14, lambda t: 140 if t < t1 + 8 else 155)   # (15 s after the change the 15-s window holds only the new speed)
        self.assertFalse(r.c.untrusted)


class Trusted(unittest.TestCase):
    def test_no_rise_rate_limit_and_no_ceiling(self):
        r = Rig()
        r.run(61, 135)
        start = r.mph
        r.run(300, 100)                    # steady, far under the 140 target: the PI wants +0.5 every step
        self.assertFalse(r.c.untrusted)
        self.assertGreater(r.max_rise_in_60(70), 0.6 + 1e-9)
        self.assertGreater(r.mph, 5.7 + 1e-9)
        ups = [x[2] for x in r.sent if x[0] >= 62 and x[1] == "speed"]
        self.assertEqual([round(b - a, 1) for a, b in zip([start] + ups, ups)][:-1], [0.5] * (len(ups) - 1))   # every step the full 0.5
        self.assertEqual(r.mph, 8.0)       # ... up to the bug guard, where it stays steering instead of being refused
        self.assertEqual(r.c.mode, "auto")

    def test_a_trusted_run_of_lost_beats_long_ago_changes_nothing(self):
        r = jog_at(5.0)
        r.run(60, 110, lost=100)           # last lost beat 100+ s ago
        self.assertFalse(r.c.untrusted)
        self.assertGreater(r.mph, 5.0)


class Steps(unittest.TestCase):
    def test_speed_command_is_not_clamped_by_a_ceiling(self):
        r = jog_at(5.0)
        r.c.command("speed", 7.0, r.t)
        r.run(10, 140)
        self.assertEqual(r.mph, 7.0)

    def test_step_up_postponed_while_untrusted(self):
        c = EasyCoach(CFG, 0.0, threshold=TARGET_THR, steps=[(300, 4.5)])
        r = Rig(c)
        r.run(61, 135)                     # warm-up done, step 1 starts at once
        self.assertEqual(r.c.phase, "steps")
        self.assertEqual(r.mph, 4.5)       # trusted: it ran
        c = EasyCoach(CFG, 0.0, threshold=TARGET_THR, steps=[(300, 4.5)])
        r = Rig(c)
        r.run(61, 135, lost=lambda t: 0 if t >= 55 else None)   # the strap loses a beat as warm-up ends
        self.assertEqual(r.c.phase, "steps")
        self.assertEqual(r.mph, 4.0)
        r.run(30, 135, lost=0)
        self.assertEqual(r.mph, 4.0)       # still postponed
        r.run(20, 135, lost=lambda t: t - 91)
        self.assertEqual(r.mph, 4.0)
        r.run(40, 135, lost=lambda t: t - 91)
        self.assertEqual(r.mph, 4.5)       # the step runs as soon as the strap is trusted again

    def test_step_down_still_happens_on_time_while_untrusted(self):
        c = EasyCoach(CFG, 0.0, threshold=TARGET_THR, steps=[(60, 5.5), (60, 4.5)])
        r = Rig(c)
        r.run(61, 135)
        r.run(5, 140)
        self.assertEqual(r.mph, 5.5)
        r.run(30, 140, lost=0)             # the strap is losing beats from 35 s into step 1 to its end (and beyond)
        self.assertTrue(r.c.untrusted)
        self.assertEqual(r.mph, 5.5)
        r.run(40, 140, lost=0)
        self.assertTrue(r.c.untrusted)
        self.assertEqual(r.mph, 4.5)       # step 2 came on time, lower


class Climb(unittest.TestCase):
    def test_climb_waits_while_untrusted(self):
        r = Rig(c=cfg(steady_s=60))
        r.run(61, 135)
        r.run(50, 140)
        r.run(30, 140, lost=0)             # the climb is due at 60 s of steady: the incline must not go up now
        self.assertEqual(r.c.phase, "steady")
        self.assertEqual(r.inc, 0.0)
        r.run(60, 140, lost=lambda t: t - 141)   # trusted again: the climb starts
        self.assertEqual(r.c.phase, "climb")
        self.assertEqual(r.inc, 15)

    def test_back_to_flat_speed_up_waits_while_untrusted(self):
        """Found by the closed-loop sim (scorecard 'lost'): the strap lost a beat during the 3-s
        countdown of the climb's end; the incline went to 0 on time (it lowers the effort) but the speed-up that
        rides with it (1.7 -> 2.6 mph) went out too, while untrusted. The speed-up must wait like any raise."""
        r = Rig(c=cfg(steady_s=60, climb_s=60, climb_speed_ratio=0.7))
        r.run(61, 135)
        r.run(70, 140)                     # steady 60 s, then the climb starts (countdown, incline 15, slower)
        self.assertEqual(r.c.phase, "climb")
        while r.c.phase == "climb":        # climb 60 s: the switch back to flat (countdown 3 s, then incline 0
            r.run(1, 140)                  # and a speed-up with it)
        self.assertIsNotNone(r.c.pending)
        self.assertGreater(r.c.pending.get("then_speed") or 0, r.mph)
        climb_mph = r.mph
        t_lost = r.t
        r.run(10, 140, lost=lambda t: t - t_lost)   # a beat lost as the countdown runs
        self.assertEqual(r.inc, 0.0)                # the incline still comes down on time
        self.assertEqual(r.mph, climb_mph)          # but the speed is held
        self.assertTrue(r.c.untrusted)


class Queued(unittest.TestCase):
    def test_queued_tests_need_tests_ok_on_today(self):
        st = {"steps_next_jog": True, "test_next_jog": "steady_hold"}
        self.assertEqual(queued_tests(st, "2030-01-03")[:2], (False, None))
        self.assertIn("NOT run", queued_tests(st, "2030-01-03")[2])
        self.assertEqual(queued_tests({**st, "tests_ok_on": "2030-01-02"}, "2030-01-03")[:2], (False, None))
        self.assertEqual(queued_tests({**st, "tests_ok_on": "2030-01-03"}, "2030-01-03"), (True, "steady_hold", None))

    def test_nothing_queued_no_note(self):
        self.assertEqual(queued_tests({}, "2030-01-03"), (False, None, None))


class Hiit(unittest.TestCase):
    def rig(self, **state):
        return Rig(HiitCoach(CFG, 0.0, state={"sessions": 5, **state}, threshold=134), CFG)

    def until(self, r, phase, hr=118, lost=None, limit=2000):
        for _ in range(limit):
            if r.c.phase == phase:
                return r
            r.run(1, hr, lost=lost)
        raise AssertionError(f"never reached {phase}; at {r.c.phase}")

    def test_interval_start_postponed_while_untrusted(self):
        r = self.rig()
        self.until(r, "pickup")
        r.run(5, 118)
        pickup = r.mph
        self.assertEqual(pickup, 5.0)
        r.run(20, 118)
        self.assertEqual(r.c.phase, "pickup")
        t1 = r.t
        r.run(20, 118, lost=0)             # the pickup's 30 s are over inside this: the interval must wait
        self.assertEqual(r.c.phase, "pickup")
        self.assertLessEqual(max(x[1] for x in r.log[-20:]), pickup)
        self.assertEqual(r.c.k, 0)
        # trusted again for long enough: the interval starts at 6.0
        r.run(60, 118, lost=lambda t: t - (t1 + 19))
        self.assertEqual(r.c.phase, "interval")
        self.assertEqual(r.mph, 6.0)

    def test_pickup_postponed_while_untrusted(self):
        r = self.rig()
        self.until(r, "easy", hr=130)
        r.run(1, 118, lost=0)
        t0 = r.t
        r.run(30, 118, lost=0)
        self.assertNotEqual(r.c.phase, "pickup")
        self.assertLess(max(r.speeds_after(t0)), 5.0)    # below the pickup speed (5.0)

    def test_nothing_heart_driven_while_untrusted_in_an_interval(self):
        r = self.rig(start_mph=6.0)
        self.until(r, "interval")
        t1 = r.t
        r.run(120, lambda t: min(150, 118 + (t - t1) * 32 / 90))   # in the band
        self.assertTrue(r.c.in_band)
        self.assertFalse(r.c.untrusted)
        r.run(10, 150, lost=0)
        t0, m0 = r.t, r.mph
        for hr in (135, 170):              # far under 150 (would speed up), far over it (would slow down)
            r.run(40, hr, lost=0, hr5=hr)
            self.assertEqual(set(r.speeds_after(t0)), {m0})

    def test_interval_end_lowers_on_time_while_untrusted(self):
        r = self.rig(start_mph=6.0)
        self.until(r, "interval")
        t1 = r.t
        r.run(200, lambda t: min(150, 118 + (t - t1) * 32 / 90))
        r.run(60, 150, lost=0)             # untrusted across the end of the 240-s interval
        self.assertTrue(r.c.untrusted)
        self.assertEqual(r.c.phase, "recovery")
        self.assertEqual(r.mph, 2.0)

    def test_no_ceiling_and_no_rise_limit_when_trusted(self):
        r = self.rig(start_mph=6.0)
        self.until(r, "interval")
        t1 = r.t
        r.run(120, lambda t: min(150, 118 + (t - t1) * 32 / 90))   # the heart climbs into the band, no jump
        self.assertFalse(r.c.untrusted)
        t0 = r.t
        r.run(60, 120)                     # the PI wants +0.5 every 5 s
        self.assertGreater(r.mph, 7.0)
        self.assertGreater(r.max_rise_in_60(t0), 0.6 + 1e-9)


if __name__ == "__main__":
    unittest.main()
