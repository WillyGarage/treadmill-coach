"""Easy-day coaching rules (coach.py). python3 -m unittest test_coach"""
import json
import unittest

from coach import EasyCoach

CFG = {"a1_aet": 0.75, "a1_easy_low": 0.85, "a1_easy_high": 1.0, "easy_min_mph": 1.0, "dropout_walk_mph": 2.0, "eval_every_s": 20,
       "easy_day": {"warmup_mph": 4.0, "warmup_max_s": 300, "warmup_end_below": 10, "warmup_min_s": 60,
                    "steady_s": 900, "climb_incline": 15, "climb_mph": 3.0, "climb_s": 900,
                    "threshold_start_bpm": 120, "a1_target": 0.85, "a1_slope": 0.03, "a1_tau_s": 90, "a1_hold_s": 0, "pi_every_s": 5, "kp": 0.12, "ki": 0.005,
                    "max_step_mph": 0.5, "climb_speed_ratio": 0.5}}
# threshold 120 -> first target heart 115, warm-up ends at heart 110


class Sim:
    """Runs the coach once a second against a belt that obeys every command (ramp: mph per second,
    None = at once). a1 windows close every 20 s when a1 is given."""

    def __init__(self, mph=0.5, inc=0.0, guidance=False, threshold=None, ramp=None, climb_ratio=None, flip_down_hr=None, cfg=None):
        self.t, self.mph, self.inc, self.ramp = 0.0, mph, inc, ramp
        self.want = mph
        self.c = EasyCoach(cfg or CFG, 0.0, threshold=threshold, guidance=guidance, climb_ratio=climb_ratio,
                           flip_down_hr=flip_down_hr)
        self.sent = []
        self.reasons = []

    def run(self, secs, hr, a1=None, a1_ok=True, gap=0.5, moving=True, obey=True, a1_hr=None, drift=2.0, slope=0.0,
            trend=None):
        for _ in range(int(secs)):
            a1_t = (self.t // 20) * 20 if a1 is not None else None
            acts = self.c.tick(self.t, self.mph if moving else 0.0, self.inc, moving, hr, a1, a1_ok,
                               gap, a1_hr if a1_hr is not None else hr, a1_t, drift, slope, a1_trend=trend)
            for a in acts:
                if a[0] in ("speed", "incline"):
                    self.sent.append((self.t, *a))
                    self.reasons.append(self.c.last_reason)
                    if obey:
                        if a[0] == "speed":
                            self.want = a[1]
                            if self.ramp is None:
                                self.mph = a[1]
                        else:
                            self.inc = a[1]
            if self.ramp and moving and abs(self.want - self.mph) > 1e-9:
                d = self.want - self.mph
                self.mph = round(self.mph + max(-self.ramp, min(self.ramp, d)), 2)
            self.t += 1
        return self

    def speeds(self):
        return [x[2] for x in self.sent if x[1] == "speed"]


def warmed(hr=115, **kw):
    """A sim past warm-up (heart reached 110 at 60 s) at 4.0 mph."""
    return Sim(**kw).run(61, hr=hr)


class Warmup(unittest.TestCase):
    def test_jumps_to_warmup_speed_after_countdown(self):
        s = Sim().run(5, hr=90)
        self.assertEqual(s.sent, [(3.0, "incline", 0.5), (3.0, "incline", 0.0), (3.0, "speed", 4.0)])
        self.assertEqual(s.c.phase, "warmup")

    def test_countdown_shows_on_screen(self):
        c = EasyCoach(CFG, 0.0)
        c.tick(0, 0.5, 0.0, True, 90, None, False, 0.5)
        self.assertEqual(c.view(0)["countdown"]["n"], 3)
        self.assertIn("4.0", c.view(0)["countdown"]["text"])

    def test_holds_speed_whatever_the_heart_does(self):
        s = Sim().run(55, hr=105)
        self.assertEqual(s.speeds(), [4.0])

    def test_ends_when_heart_reaches_110_after_a_minute(self):
        s = Sim().run(30, hr=111)
        self.assertEqual(s.c.phase, "warmup")      # too early
        s.run(31, hr=111)
        self.assertEqual(s.c.phase, "steady")

    def test_ends_at_5_minutes_at_the_latest(self):
        s = Sim().run(299, hr=95)
        self.assertEqual(s.c.phase, "warmup")
        s.run(2, hr=95)
        self.assertEqual(s.c.phase, "steady")

    def test_incline_goes_flat_first(self):
        s = Sim(inc=5.0).run(5, hr=90)
        self.assertEqual([x[1:] for x in s.sent], [("incline", 0.0), ("speed", 4.0)])


class LevelAtStart(unittest.TestCase):
    """A workout stopped seconds after "incline 0" can leave the deck raised; the console reports the
    incline it was last told, so it can say 0 with the deck up. Every workout start levels the deck."""

    def test_console_says_flat_still_levels_with_a_nudge(self):
        s = Sim(inc=0.0).run(5, hr=90)
        self.assertEqual([x[1:] for x in s.sent], [("incline", 0.5), ("incline", 0.0), ("speed", 4.0)])
        self.assertEqual(s.c.target_inc, 0.0)
        self.assertEqual(s.inc, 0.0)

    def test_console_says_raised_goes_straight_to_zero(self):
        s = Sim(inc=15.0).run(5, hr=90)
        self.assertEqual([x[1:] for x in s.sent], [("incline", 0.0), ("speed", 4.0)])

    def test_nudge_is_not_a_takeover(self):
        s = Sim(inc=0.0).run(60, hr=90)
        self.assertEqual(s.c.mode, "auto")
        self.assertEqual(s.c.target_inc, 0.0)

    def test_hiit_and_max_test_level_too(self):
        from hiit import HiitCoach
        from ramp import RampCoach
        for cls in (HiitCoach, RampCoach):
            c = cls(CFG, 0.0)
            sent = []
            for t in range(6):
                sent += [a for a in c.tick(float(t), 0.5, 0.0, True, 90, None, False, 0.5) if a[0] != "beep"]
            self.assertEqual(sent[:2], [("incline", 0.5), ("incline", 0.0)], cls.__name__)

    def test_key_pressed_during_ramp_is_noticed_once_it_settles(self):
        s = Sim().run(8, hr=90)
        s.mph = 3.0
        s.run(15, hr=90)
        self.assertEqual(s.c.mode, "manual")

    def test_slow_belt_ramp_is_not_a_takeover(self):
        s = Sim(ramp=0.3).run(30, hr=90)
        self.assertEqual(s.c.mode, "auto")
        self.assertAlmostEqual(s.mph, 4.0)


class Steady(unittest.TestCase):
    """Cascade: each clean alpha1 window moves the target heart rate by 4 x (alpha1 - 0.925);
    a PI on heart rate vs that target sets the speed every 5 s. In warmed() the first window
    that counts closes at 120 s (no pre-belt beats)."""

    def test_heart_over_target_slows_within_seconds(self):
        s = warmed().run(10, hr=121)                 # target 115
        self.assertLess(s.mph, 4.0)

    def test_heart_under_target_speeds_up(self):
        s = warmed().run(10, hr=108)
        self.assertGreater(s.mph, 4.0)

    def test_on_target_holds(self):
        s = warmed().run(120, hr=115)
        self.assertEqual(s.speeds(), [4.0])

    def test_high_alpha1_raises_target_then_speed(self):
        s = warmed().run(160, hr=115, a1=1.25)      # alpha1 1.1-1.3 with the heart steady: the speed must rise
        self.assertGreater(s.c.target(), 115)
        self.assertGreater(s.mph, 4.0)

    def test_low_alpha1_lowers_target_then_speed(self):
        s = warmed().run(160, hr=115, a1=0.6)
        self.assertLess(s.c.target(), 115)
        self.assertLess(s.mph, 4.0)

    def test_alpha1_on_target_leaves_target(self):
        s = warmed().run(300, hr=115, a1=0.85)
        self.assertEqual(s.c.target(), 115)

    def test_one_odd_window_moves_target_little(self):
        s = warmed().run(70, hr=115, a1=0.85)
        s.run(20, hr=115, a1=0.35)                   # windows swing 1.1 -> 0.35 -> 1.3
        self.assertGreaterEqual(s.c.target(), 111)   # implied 98, weighted 20/90: about -4 bpm

    def test_noisy_windows_ignored(self):
        s = warmed().run(300, hr=115, a1=0.3, a1_ok=False)    # artifacts over 5%: not a reading at all
        self.assertEqual(s.c.target(), 115)

    def test_every_window_counts_moving_ones_less(self):
        """Ignoring most readings is not the answer: gating on a steady heart threw most of them away.
        Every window votes; one whose heart moved a lot votes less."""
        for a1, sign in ((1.4, 1), (0.3, -1)):
            moved = warmed().run(120, hr=115, a1=a1, drift=6.0).c.target()        # no trend given: from drift
            self.assertEqual((moved - 115) * sign > 0, True, a1)
            calm = warmed().run(120, hr=115, a1=a1, trend=0.0).c.target()
            wild = warmed().run(120, hr=115, a1=a1, trend=18.0).c.target()
            self.assertGreater(abs(calm - 115), abs(wild - 115), a1)              # weight 0.07 at 18 bpm/min
            self.assertNotEqual(wild, 115, a1)                                     # but never zero
            self.assertNotEqual(warmed().run(120, hr=115, a1=a1, drift=None).c.target(), 115)

    def test_rising_heart_above_threshold_is_corrected(self):
        """A rising heart at higher rates reads alpha1 high (+0.03 per bpm/min, up to 4): 0.95 rising at 4
        bpm/min at 140 is really about 0.83, so the target goes down, not up. Below 130: no correction."""
        import coach
        self.assertAlmostEqual(coach.a1_corrected(0.95, 140, 4.0), 0.83, places=3)
        self.assertAlmostEqual(coach.a1_corrected(0.95, 140, 10.0), 0.83, places=3)   # capped
        self.assertEqual(coach.a1_corrected(0.95, 120, 4.0), 0.95)                      # below 130
        self.assertEqual(coach.a1_corrected(0.95, 140, -4.0), 0.95)                     # falling: none
        self.assertAlmostEqual(coach.a1_weight(0.0), 1.0)
        self.assertAlmostEqual(coach.a1_weight(5.0), 0.5)
        self.assertAlmostEqual(coach.a1_weight(None, 4.5), coach.a1_weight(3.0))

    def test_one_command_moves_at_most_half_a_mph(self):
        s = warmed().run(6, hr=170)
        self.assertGreaterEqual(s.mph, 3.5)
        self.assertNotIn("countdown", s.c.view(s.t))

    def test_no_cap(self):
        # no cap of the coach's own; it only stops asking at the
        # bug guard, where a refused command would end steering for the workout
        s = warmed().run(880, hr=100)                # (climb starts at 960)
        self.assertEqual(s.mph, 8.0)
        self.assertEqual(s.c.mode, "auto")

    def test_floor(self):
        s = warmed().run(800, hr=160)
        self.assertGreaterEqual(min(s.speeds()), 1.0)

    def test_screen_shows_alpha1_and_target_direction(self):
        s = warmed().run(160, hr=115, a1=1.25)
        v = s.c.view(s.t)
        self.assertEqual(v["a1_med"], 1.25)
        self.assertEqual(v["aim_trend"], "up")
        self.assertIsNotNone(v["next_check_s"])


class Improvements(unittest.TestCase):
    """Climb by a percentage, hold alpha1 after changes, learn."""

    def cfg(self, **over):
        import copy
        c = copy.deepcopy(CFG)
        c["easy_day"].update(over)
        return c

    def test_climb_speed_is_a_percentage_of_the_current_speed(self):
        s = Sim(cfg=self.cfg(climb_speed_ratio=0.5)).run(61, hr=112)
        s.run(960 - 61, hr=115)
        before = s.mph
        s.run(5, hr=115)
        late = [x for x in s.sent if x[0] >= 960 and x[1] == "speed"]
        self.assertEqual(late[0][2], round(before * 0.5, 1))

    def test_alpha1_counts_right_after_warmup(self):
        """No hold after warm-up (it cost time near the aim on the scorecard)."""
        s = Sim(cfg=self.cfg(a1_hold_s=150)).run(61, hr=112)
        start = s.c.target()
        s.run(60, hr=115, a1=0.45)
        self.assertLess(s.c.target(), start)

    def test_climb_does_not_reset_the_target(self):
        """Only alpha1 moves the target: the climb does not set it to the current heart."""
        s = Sim(cfg=self.cfg(a1_hold_s=150)).run(61, hr=112).run(960 - 61 - 3, hr=131)
        before = s.c.target()
        s.run(5, hr=131)
        self.assertEqual(s.c.phase, "climb")
        self.assertLessEqual(abs(s.c.target() - before), 1)

    def test_no_flip_jumps(self):
        """Three windows on the other side of 0.85 must not jump the target straight to their
        heart rate -2 / +2, whatever the smoothing. Every window is only averaged in (a1_tau_s)."""
        s = Sim(cfg=self.cfg(a1_tau_s=900, flip_n=3)).run(61, hr=112)   # slow smoothing: a window moves it 2%
        s.run(100, hr=135, a1=1.3, a1_hr=135)
        before = s.c.target()
        self.assertLess(before, 120)
        s.run(60, hr=140, a1=0.5, a1_hr=140)          # 3 windows below (20 s apart in this sim): a flip rule would jump to 138
        self.assertLessEqual(abs(s.c.target() - before), 2)
        self.assertEqual(s.c.flips, [])
        self.assertEqual(s.c.snapshot(s.t)["settings"]["flip_n"], 999)

    def test_last_flip_down_no_longer_sets_the_start(self):
        c = EasyCoach(CFG, 0.0, threshold=130, flip_down_hr=141)
        self.assertEqual(c.target(), 125)

    def test_learns_climb_ratio_when_hearts_match(self):
        s = Sim(cfg=self.cfg(climb_speed_ratio=0.5)).run(61, hr=112)
        s.run(960 - 61, hr=115)
        flat = s.mph
        s.run(905, hr=115)                            # climb, then flat again
        self.assertEqual(s.c.phase, "flat")
        self.assertIsNotNone(s.c.learned_ratio)
        self.assertGreater(s.c.learned_ratio, 0.2)


class Simulated(unittest.TestCase):
    """Whole walks against sim_coach.Walker: heart lag, drift, strap noise, and made-up alpha1 wobble
    (sd 0.2, 20-s autocorrelation 0.5, a minute-4-6 dip)."""

    def test_true_alpha1_sits_near_085_rarely_hard(self):
        import sim_coach                              # aim at 0.85, the hard edge of easy
        for aet, at4 in ((125, 120), (130, 115), (145, 110)):
            c, tr = sim_coach.walk(aet=aet, at4=at4)
            w = [x[6] for x in tr if x[0] >= 480]
            self.assertTrue(0.78 <= sum(w) / len(w) <= 0.95, (aet, sum(w) / len(w)))
            self.assertLess(sim_coach.too_hard(c, tr), 0.12, aet)

    def test_a_walk_speeds_up(self):
        import sim_coach                              # alpha1 1.1-1.3 at 3.8 mph: easier than the aim
        c, tr = sim_coach.walk(aet=130, at4=115)
        flat = [x for x in tr if 480 <= x[0] < 900]
        self.assertGreater(max(x[2] for x in flat), 5.0)           # it does go faster than 4
        true = sum(x[6] for x in flat) / len(flat)
        self.assertTrue(0.85 <= true <= 1.05, true)                 # and lands in the easy band


class BeatHeart:
    """A simulated heart that produces BEATS, so alpha1 comes out of the real calculation and nothing
    about its faults is assumed. Heart rate goes to a speed-dependent steady state (130 bpm at 4.0 mph,
    20 bpm per mph: round, made-up numbers) with a 50-s lag. Each beat's interval is 60000 / heart
    rate plus a small variation, rounded to whole ms as the strap reports it: fractal (alpha1 about 1.0)
    and 1.5 ms wide well below the aerobic threshold, random (0.55) and 0.3 ms wide well above it. In a
    steady state alpha1 then reads 1.0 at 130 bpm, 0.85 at about 135 (the right target), 0.7 at 138 and
    0.57 at 148. With a plain calculation (no early-beat repair, no detrending) its windows above 135 bpm
    read lower when the heart rate is flat and higher when it rises."""

    def __init__(self, seed=1, aet=140.0, at4=130.0, gain=20.0, tau=50.0):
        import random
        self.aet, self.at4, self.gain, self.tau = aet, at4, gain, tau
        self.hr, self.rng = 90.0, random.Random(seed)
        self.t, self.next_beat, self.beats, self.true = 0.0, 0.0, [], []
        self.ar = [0.0] * 4

    def _variation(self):
        k = max(0.0, min(1.0, (self.hr - (self.aet - 12)) / 24))   # 0 well below the threshold, 1 well above
        slow = 0.0
        for j, mem in enumerate((2.0, 8.0, 32.0, 128.0)):          # fractal-like: four memories, 2 to 128 beats
            phi = 1 - 1 / mem
            self.ar[j] = phi * self.ar[j] + self.rng.gauss(0, (1 - phi * phi) ** 0.5)
            slow += self.ar[j] / 2.0
        return (1.5 + (0.3 - 1.5) * k) * ((1 - k) * slow + k * self.rng.gauss(0, 1))

    def step(self, mph):
        self.hr += ((self.at4 + self.gain * (mph - 4.0) if mph > 0 else 75.0) - self.hr) / self.tau
        self.t += 1.0
        self.true.append(self.hr)
        while self.next_beat <= self.t:
            rr = int(round(60000.0 / self.hr + self._variation()))
            self.next_beat += rr / 1000.0
            self.beats.append((self.next_beat, rr))
        self.beats = self.beats[-700:]

    def hr15(self):
        import strap_stress as SS
        return SS.avg_hr([b[1] for b in self.beats if b[0] >= self.t - 15])


def window_as_it_was(beats, t, window=120.0):
    """The plain calculation (what dfa_at improves on): the 20% artifact rule, plain DFA, and
    drift = last 30 s minus first 30 s (whole bpm)."""
    import statistics
    import strap_stress as SS
    seg = [b for b in beats if t - window <= b[0] <= t]
    rr = [b[1] for b in seg]
    kept, bad = SS.clean(rr)
    good = [x for x in kept if x is not None]
    first30 = SS.avg_hr([b[1] for b in seg if b[0] < t - window + 30])
    last30 = SS.avg_hr([b[1] for b in seg if b[0] >= t - 30])
    return {"alpha1": SS.dfa_alpha1(good), "hr": round(60000 / statistics.mean(good), 1),
            "artifact_pct": round(100 * bad / len(rr), 1), "drift": abs(last30 - first30) if first30 and last30 else None}


class ClosedLoop(unittest.TestCase):
    """A feedback runaway: alpha1 reads "easy" while the heart rate is rising, the coach raises the target
    and the speed, the heart rises, alpha1 reads "easy" again, and the target climbs far past the right
    one. A replay of a recording cannot show that loop (the recorded heart does not answer the new
    speeds), so here the coach drives a BeatHeart from example settings."""

    LIVE = {"a1_slope": 0.02, "a1_tau_s": 300, "ki": 0.003, "kp": 0.12, "pi_deadband_mph": 0.2, "pi_reverse_deadband_mph": 0.3, "pi_reverse_window_s": 120, "steady_s": 3600}   # the example settings
    RIGHT = 135    # where BeatHeart's alpha1 is 0.85 in a steady state

    def jog(self, seed, as_it_was=False, still_high_while_rising=0.0, minutes=18):
        """-> (highest target, mean target after minute 8, highest heart rate, highest speed, windows used)."""
        import copy
        from unittest import mock
        import coach
        import strap_stress as SS
        cfg = copy.deepcopy(CFG)
        cfg["easy_day"].update(self.LIVE)
        if as_it_was:   # the old settings and rules that let the runaway happen, not today's
            cfg["easy_day"].update({"a1_slope": 0.03, "a1_tau_s": 90, "pi_reverse_deadband_mph": 0, "pi_deadband_mph": 0.15})
        h = BeatHeart(seed)
        c = EasyCoach(cfg, 0.0, threshold=142.0)          # a start a little high: first target 137
        mph, w, rows = 0.5, None, []
        old_rules = (mock.patch.object(coach, "a1_corrected", lambda a1, hr, tr: a1),
                     mock.patch.object(coach, "a1_weight", lambda tr, drift=None: 1.0 if drift is not None and drift <= 12 else 0.0),
                     mock.patch.object(coach, "A1_EARLY_WEIGHT", 1.0))   # early readings had a full say then
        import contextlib
        with contextlib.ExitStack() as stack:
            if as_it_was:
                for m in old_rules:
                    stack.enter_context(m)
            for t in range(1, minutes * 60):
                h.step(mph)
                if t >= 125 and t % 5 == 0:
                    w = window_as_it_was(h.beats, float(t)) if as_it_was else SS.dfa_at(h.beats, float(t))
                    if still_high_while_rising and w["alpha1"] is not None:
                        rise = sum(h.true[-30:]) / 30 - sum(h.true[-120:-90]) / 30
                        w["alpha1"] += still_high_while_rising * max(0.0, min(8.0, rise))
                a1, a1_hr, a1_t, drift = (w["alpha1"], w["hr"], float(t - t % 5), w["drift"]) if w else (None,) * 4
                trend = w.get("trend") if w and not as_it_was else None
                ok = bool(w and w["alpha1"] is not None and w["artifact_pct"] <= 5)
                for act in c.tick(float(t), mph, 0.0, True, h.hr15(), a1, ok, 0.5, a1_hr, a1_t, drift, 0.0, a1_trend=trend):
                    if act[0] == "speed":
                        mph = act[1]
                if c.phase != "warmup":
                    rows.append((t, c.target(), h.hr, mph))
        late = [r[1] for r in rows if r[0] >= 480]
        return max(r[1] for r in rows), sum(late) / len(late), max(r[2] for r in rows), max(r[3] for r in rows), c.readings

    def test_the_heart_model_has_a_threshold(self):
        import statistics
        import strap_stress as SS

        def steady(hr):
            vals = []
            for seed in range(7):
                h = BeatHeart(seed)
                h.hr = hr
                for _ in range(400):
                    h.step(4.0 + (hr - h.at4) / h.gain)
                vals.append(SS.dfa_at(h.beats, h.t)["alpha1"])
            return statistics.median(vals)
        self.assertGreater(steady(130), 0.95)
        self.assertTrue(0.75 < steady(self.RIGHT) < 0.95)
        self.assertLess(steady(148), 0.65)

    def test_as_it_was_the_target_runs_away(self):
        for seed in (1, 2, 3):
            top, late, heart, mph, used = self.jog(seed, as_it_was=True)
            self.assertGreaterEqual(top, self.RIGHT + 13, seed)       # the runaway tops out well above the right target
            self.assertGreater(late, self.RIGHT + 8, seed)            # and it stays up
            self.assertGreater(heart, 148, seed)                      # the heart is taken well past the threshold
            self.assertGreaterEqual(mph, 5.2, seed)

    def test_now_it_holds_near_the_right_target(self):
        for seed in (1, 2, 3):
            top, late, heart, mph, used = self.jog(seed)
            self.assertLessEqual(top, self.RIGHT + 5, seed)
            self.assertTrue(self.RIGHT - 3 <= late <= self.RIGHT + 3, (seed, late))
            self.assertLess(heart, self.RIGHT + 7, seed)
            self.assertLessEqual(mph, 4.9, seed)
            self.assertGreater(used, 150, seed)                       # of about 155 windows: every window counts (weighted)

    def test_holds_even_if_a_rising_heart_still_read_easier(self):
        """BeatHeart's heart rate moves smoothly, and for that the repaired calculation is exact. The
        Real hearts are less kind: a rise can still read a little higher after the repair. Put a bias
        three times the corrected one (0.036 per bpm of rise) on top of every reading: the weighting
        and the correction keep the loop closed."""
        for seed in (1, 2):
            top, late, heart, mph, used = self.jog(seed, still_high_while_rising=0.036)
            self.assertLessEqual(top, self.RIGHT + 6, seed)
            self.assertTrue(self.RIGHT - 3 <= late <= self.RIGHT + 4, (seed, late))
            self.assertLess(heart, self.RIGHT + 8, seed)


class Climb(unittest.TestCase):
    def test_incline_and_speed_together_at_15_minutes(self):
        s = warmed().run(960 - 61 + 5, hr=115)
        late = [x for x in s.sent if x[0] >= 960]
        self.assertEqual([x[1:] for x in late], [("incline", 15), ("speed", 2.0)])   # half of 4.0 (a percentage)
        self.assertEqual(late[0][0], 963)
        self.assertEqual(s.c.phase, "climb")

    def test_no_speed_change_if_already_slower(self):
        s = warmed().run(400, hr=125, a1=0.5)       # slowed well under 3.0
        s.run(960 - 461, hr=115)
        self.assertLess(s.mph, 3.0)
        n = len(s.sent)
        s.run(5, hr=115)
        self.assertEqual([x[1] for x in s.sent[n:]], ["incline"])

    def test_steers_on_the_climb(self):
        s = warmed().run(960 - 61 + 5, hr=115)      # incline + half the speed (2.0) sent at 963
        s.run(60, hr=125, a1=0.6)
        self.assertLess(s.mph, 2.0)

    def test_climb_starts_at_last_climbs_good_speed(self):
        s = Sim(climb_ratio=0.6).run(61, hr=112).run(960 - 61, hr=115)
        before = s.mph
        s.run(5, hr=115)
        self.assertEqual([x[1:] for x in s.sent if x[0] >= 960], [("incline", 15), ("speed", round(before * 0.6, 1))])

    def test_climb_starts_from_the_flat_average_not_the_last_step(self):
        # The flat averaged a lower speed for 3 min, then the PI stepped up a few seconds before the
        # switch: the climb must start from the average, not from that last step.
        cfg = json.loads(json.dumps(CFG))
        cfg["easy_day"].update(climb_speed_ratio=0.72)
        s = Sim(cfg=cfg).run(61, hr=112).run(950 - 61, hr=115)      # settled on the flat
        flat = s.mph
        s.run(10, hr=100)                                            # heart dips: the PI steps up just before
        stepped = s.mph
        self.assertGreaterEqual(stepped, flat + 0.3)
        s.run(5, hr=115)
        climb = [x[2] for x in s.sent if x[0] >= 960 and x[1] == "speed"]
        self.assertLess(climb[0], round(stepped * 0.72, 1))          # not 0.72 x the last step
        self.assertLessEqual(climb[0], round(flat * 0.72, 1) + 0.1)  # 0.72 x the flat's average

    def test_remembers_the_climb_speed_alpha1_liked(self):
        s = warmed().run(960 - 61 + 5, hr=115)
        s.run(100, hr=115, a1=0.85)
        self.assertEqual(s.c.climb_good_mph, 2.0)

    def test_key_during_climb_countdown_cancels_it(self):
        s = warmed().run(960 - 61 + 1, hr=115)
        self.assertIsNotNone(s.c.pending)
        s.mph = 4.1
        s.run(3, hr=115)
        self.assertEqual(s.c.mode, "manual")
        self.assertEqual([x for x in s.sent if x[0] >= 960], [])

    def test_warmup_is_extra_time(self):
        s = warmed()                                 # warm-up ended at 1:00
        v = s.c.view(s.t)
        self.assertEqual(v["total_s"], 60 + 900 + 900)
        self.assertEqual([x[1:] for x in v["timeline"]], [(0, 60), (60, 960), (960, 1860)])
        self.assertEqual(Sim().c.view(0)["total_s"], 300 + 1800)   # before it ends: assume the full 5 min

    def test_after_the_climb_back_to_flat_and_keeps_steering(self):
        s = warmed().run(1860 - 61 + 5, hr=115)      # incline down, keep holding alpha1 until STOP
        self.assertEqual(s.c.phase, "flat")
        self.assertEqual(s.c.mode, "auto")
        self.assertEqual(s.inc, 0.0)
        s.run(60, hr=125)
        self.assertLess(s.mph, 3.0)                  # still steering
        s.run(1200, hr=115)
        self.assertEqual(s.c.phase, "flat")          # no end: only STOP ends it


class DeckGlide(unittest.TestCase):
    """When the incline changes the treadmill reports the new value at once, but the deck takes far longer
    (about 40 s for 15%) while the speed changes in seconds, so the effort drops for the whole tilt. With
    deck_glide_s the speed follows the deck in 0.1-mph steps."""

    def cfg(self, glide=40):
        c = json.loads(json.dumps(CFG))
        c["easy_day"].update(climb_speed_ratio=0.5, deck_glide_s=glide)
        return c

    def test_climb_start_incline_first_then_speed_follows_the_deck(self):
        s = Sim(cfg=self.cfg()).run(61, hr=112).run(960 - 61 + 10, hr=115)
        late = [x for x in s.sent if x[0] >= 960]
        self.assertEqual(late[0][1:], ("incline", 15))
        self.assertTrue(all(x[1] == "speed" for x in late[1:]))
        self.assertGreater(late[1][2], 3.5)                       # no 4.0 -> 2.0 at once
        b = s.c.glide["b"]
        self.assertLess(b, 2.1)
        s.run(45, hr=115)
        sp = [x for x in s.sent if x[0] >= 960 and x[1] == "speed"]
        self.assertAlmostEqual(sp[-1][2], b)
        self.assertTrue(all(abs(b[2] - a[2]) <= 0.1 + 1e-9 for a, b in zip(sp, sp[1:])))
        self.assertGreaterEqual(sp[-1][0] - late[0][0], 35)       # spread over the deck's ~40 s
        self.assertIsNone(s.c.glide)

    def test_no_steering_while_gliding_then_steering_again(self):
        s = Sim(cfg=self.cfg()).run(61, hr=112).run(960 - 61 + 5, hr=115)
        s.run(20, hr=140)                                         # heart far over target mid-glide: glide only
        sp = [x[2] for x in s.sent if x[0] >= 960 and x[1] == "speed"]
        self.assertTrue(all(abs(b - a) <= 0.1 + 1e-9 for a, b in zip(sp, sp[1:])))
        s.run(60, hr=140)
        self.assertLess(s.mph, 2.0)                               # after the deck: the PI steers again

    def test_climb_end_speed_up_follows_the_deck_down(self):
        s = Sim(cfg=self.cfg()).run(61, hr=112).run(1860 - 61 + 5, hr=115)
        end = [x for x in s.sent if x[0] >= 1860]
        self.assertEqual(end[0][1:], ("incline", 0.0))
        self.assertTrue(all(abs(b[2] - a[2]) <= 0.1 + 1e-9 for a, b in zip(end[1:], end[2:])))

    def test_raise_waits_on_a_lost_beat(self):
        s = Sim(cfg=self.cfg()).run(61, hr=112).run(1860 - 61 + 5, hr=115)
        s.c.untrusted = True
        s.c._frozen = lambda: True
        n, mph = len(s.sent), s.mph
        s.run(30, hr=115)
        self.assertEqual(s.mph, mph)                              # no speed-up while the reading is doubtful
        s.c._frozen = lambda: False
        s.run(60, hr=115)
        self.assertGreater(s.mph, mph)

    def test_pause_mid_glide_resumes_at_the_climb_speed(self):
        s = Sim(cfg=self.cfg()).run(61, hr=112).run(960 - 61 + 15, hr=115)
        self.assertIsNotNone(s.c.glide)
        b = s.c.glide["b"]
        s.run(5, hr=115, moving=False)
        self.assertIsNone(s.c.glide)
        self.assertAlmostEqual(s.c.target_mph, b)

    def test_off_by_default(self):
        c = json.loads(json.dumps(CFG))
        c["easy_day"].update(climb_speed_ratio=0.5)
        s = Sim(cfg=c).run(61, hr=112).run(960 - 61 + 5, hr=115)
        late = [x[1:] for x in s.sent if x[0] >= 960]
        self.assertEqual([x[0] for x in late], ["incline", "speed"])
        self.assertLess(late[1][1], 2.1)                          # all at once, as before


class SwitchReadings(unittest.TestCase):
    """Right after the climb switch alpha1 can read oddly (2-min windows spanning the switch's heart dip and
    rise) and push the target around. With a1_switch_s / a1_switch_weight those windows keep a part of their say."""

    def run_climb(self, weight):
        c = json.loads(json.dumps(CFG))
        c["easy_day"].update(climb_speed_ratio=0.7, a1_switch_s=240, a1_switch_weight=weight)
        s = Sim(cfg=c).run(61, hr=112).run(960 - 61 + 10, hr=115, a1=0.85)
        before = s.c.target()
        s.run(120, hr=115, a1=1.4)              # "easy" readings right after the switch
        return s.c.target() - before

    def test_switch_readings_move_the_target_less(self):
        full, half = self.run_climb(1.0), self.run_climb(0.5)
        self.assertGreater(full, 0)
        self.assertLess(half, full * 0.75)
        self.assertGreater(half, 0)             # weighted, never thrown away


class ClimbPredict(unittest.TestCase):
    """easy_day climb_predict (EasyCoach._pm_*): on the 15% climb the PI steers on the measured heart plus what
    the model says is still to come from speeds already run (a Smith predictor), so it stops pushing after a change that
    is already on its way. The test heart is deliberately NOT the coach's model (gain 28 vs 25, lags 85/135 vs 60/120,
    12 s late vs 10), so the gain shown here is not the model agreeing with itself."""

    LIVE = dict(climb_speed_ratio=0.75, pi_deadband_mph=0.2, pi_reverse_deadband_mph=0.3, pi_reverse_window_s=120,
                climb_ki_scale=0.5, climb_ki_after_s=240, ki=0.003)

    def cfg(self, predict):
        c = json.loads(json.dumps(CFG))
        c["easy_day"].update(self.LIVE)
        if predict is not None:
            c["easy_day"]["climb_predict"] = predict
        return c

    @staticmethod
    def heart(s, state, gain15=28.0, up=85.0, down=135.0, dead=12):
        """One second of a lagging heart for the belt the sim is on; returns the 15-s average, rounded."""
        k = min(1.0, s.inc / 15.0)
        ss = 60.0 + 16.0 * s.mph + (gain15 - 16.0) * s.mph * k - 8.0 * k
        state["in"].append(ss)
        x = state.get("x", ss)
        d = state["in"][max(0, len(state["in"]) - 1 - dead)]
        x += (d - x) / (up if d > x else down)
        state["x"] = x
        state["out"].append(x)
        w = state["out"][-15:]
        return round(sum(w) / len(w))

    def climb_run(self, predict, step_bpm=-6, minutes=12, frozen_at=None):
        """Flat until the climb, then hold the target, step it at the climb's minute 5; -> (sim, speeds on the climb)."""
        s = Sim(cfg=self.cfg(predict), threshold=None)
        st = {"in": [], "out": []}
        hr = 75
        for t in range(960 + 60 * minutes):
            if t == 30:
                s.c.command("target", 115 + 5 - 5, now=s.t, mins=60)   # the target heart holds (no alpha1 here)
            if t == 960 + 300:
                s.c.command("target", s.c.target() + step_bpm, now=s.t, mins=60)
            if frozen_at is not None and t == frozen_at:
                s.c.untrusted = True
                s.c._frozen = lambda: True
            s.run(1, hr=hr)
            hr = self.heart(s, st)
        climb = [x for x in s.sent if x[1] == "speed" and x[0] >= 960 + 60]
        return s, climb

    @staticmethod
    def reversals(speeds):
        n, last = 0, 0
        for a, b in zip(speeds, speeds[1:]):
            if abs(b - a) >= 0.05:
                d = 1 if b > a else -1
                n += bool(last and d != last)
                last = d
        return n

    def test_off_by_default(self):
        s = Sim(cfg=self.cfg(None))
        self.assertIsNone(s.c._pm_cfg())
        s.run(61, hr=112).run(960, hr=115)
        self.assertIsNone(getattr(s.c, "_pm_x", None))             # no model runs at all
        a = self.climb_run(None)[0].sent
        b = self.climb_run({"on": False})[0].sent
        self.assertEqual(a, b)                                     # "on": false is the same coach

    def after_steps(self, predict):
        """Target steps of -10..+10 bpm at the climb's minute 5: (reversals, speed changes) in the 5 min after, summed."""
        rev = n = 0
        for step in (-10, -6, -4, 4, 6, 10):
            _, cl = self.climb_run(predict, step_bpm=step)
            at = 960 + 300
            sp = [x[2] for x in cl if x[0] < at][-1:] + [x[2] for x in cl if at <= x[0] < at + 300]
            rev, n = rev + self.reversals(sp), n + len(sp) - 1
        return rev, n

    def test_target_step_on_the_climb_fewer_reversals(self):
        rp, np_ = self.after_steps(None)
        self.assertGreaterEqual(rp, 10)                            # the plain PI overshoots and comes back on this heart
        for pred in ({"ahead_s": 10}, {"ahead_s": 10, "kp_scale": 0.8}):
            rq, nq = self.after_steps(pred)
            self.assertLess(rq, rp, pred)
            self.assertLess(nq, np_ * 0.75, pred)                  # and far fewer speed changes for the same steps

    def test_predicted_still_to_come_has_the_right_sign(self):
        s = Sim(cfg=self.cfg({"ahead_s": 10})).run(61, hr=112).run(960 - 61 + 120, hr=115)
        self.assertEqual(s.c.phase, "climb")
        cp = s.c._pm_cfg()
        s.run(200, hr=115)
        self.assertAlmostEqual(s.c._pm_to_come(cp), 0.0, delta=0.3)   # settled: nothing still to come
        s.mph += 0.5                                               # the belt just sped up
        s.run(20, hr=115)
        self.assertGreater(s.c._pm_to_come(cp), 1.0)               # more heart on its way

    def test_freeze_still_holds_the_speed(self):
        s, _ = self.climb_run({"ahead_s": 10}, minutes=4, frozen_at=960 + 60)
        held = [x for x in s.sent if x[1] == "speed" and x[0] > 960 + 60]
        self.assertEqual(held, [])                                 # frozen: no heart-driven change either way

    def test_no_beats_holds_and_bug_guard_still_caps(self):
        s = Sim(cfg=self.cfg({"ahead_s": 10})).run(61, hr=112).run(960 - 61 + 60, hr=115)
        n, mph = len(s.sent), s.mph
        s.run(60, hr=None, gap=15.0)
        self.assertEqual(len(s.sent), n)
        self.assertEqual(s.mph, mph)
        s.run(900, hr=60)                                          # heart far under target for long: speed climbs
        self.assertLessEqual(max(s.speeds()), 8.0)                 # never past the 8.0 bug guard


class ClimbFinerSteps(ClimbPredict):
    """On the climb each 0.3-mph step can move the heart several bpm against a 2-bpm band, which feels like a
    see-saw. easy_day climb_deadband_mph / climb_reverse_deadband_mph (0.15 / 0.2) replace the flat's 0.2 / 0.3
    on the climb only, with the predictor's gains at 0.6 / 1.0 (speeds are whole tenths, so in practice a turn-back
    needs 0.2 instead of 0.3 mph). climb_lead_s (a derivative on the measured heart) exists for
    tests and stays off: on the 15-s reading's wobble it chattered."""

    NEW = {"climb_deadband_mph": 0.15, "climb_reverse_deadband_mph": 0.2}

    def run_with(self, extra, predict={"ahead_s": 10, "kp_scale": 0.6, "ki_scale": 1.0}, step=-6):
        live = dict(self.LIVE)
        try:
            self.LIVE = {**live, **extra}
            return self.climb_run(predict, step_bpm=step)
        finally:
            self.LIVE = live

    def test_off_by_default_is_the_old_coach(self):
        a = self.run_with({})[0].sent
        b = self.run_with({"climb_deadband_mph": None})[0].sent
        self.assertEqual(a, b)

    def test_smaller_steps_on_the_climb_only(self):
        sizes = lambda cl: [round(abs(b[2] - a[2]), 2) for a, b in zip(cl, cl[1:]) if abs(b[2] - a[2]) >= 0.05]
        old = [x for st in (-6, 6) for x in sizes(self.run_with({}, step=st)[1])]
        new = [x for st in (-6, 6) for x in sizes(self.run_with(self.NEW, step=st)[1])]
        self.assertTrue(new)
        self.assertLess(sum(new) / len(new), sum(old) / len(old))
        a, _ = self.run_with({})
        b, _ = self.run_with(self.NEW)
        flat = lambda sim: [x for x in sim.sent if x[1] == "speed" and x[0] < 960]
        self.assertEqual(flat(a), flat(b))                          # the flat is untouched

    def test_heart_trend_slope(self):
        s = Sim(cfg=self.cfg(None))
        for i in range(7):
            v = s.c._hr_trend(100.0 + 5 * i, 130 + i, 30)          # +1 bpm every 5 s
        self.assertAlmostEqual(v, 0.2, places=6)


class Takeover(unittest.TestCase):
    def test_console_key_manual_until_next_phase(self):
        s = warmed().run(10, hr=115)
        s.mph = 4.5                                  # a console key: speed up
        s.run(5, hr=125)
        self.assertEqual(s.c.mode, "manual")
        n = len(s.sent)
        s.run(400, hr=125)
        self.assertEqual(len(s.sent), n)             # hands off
        s.run(960 - 476 + 40, hr=125)
        self.assertEqual(s.c.mode, "auto")           # climb takes over again, from where it was left
        self.assertEqual(s.c.phase, "climb")

    def test_single_key_presses_noticed(self):
        s = warmed().run(30, hr=115)
        s.mph = 4.1
        s.run(6, hr=115)
        self.assertEqual(s.c.mode, "manual")
        s = warmed().run(30, hr=115)
        s.inc = 0.5
        s.run(6, hr=115)
        self.assertEqual(s.c.mode, "manual")

    def test_retake_does_not_flip_straight_back_to_manual(self):
        s = Sim().run(25, hr=90)                     # after the 0.5 -> 4.0 ramp allowance
        s.mph = 3.0                                  # took over in warm-up
        s.run(5, hr=90)
        self.assertEqual(s.c.mode, "manual")
        s.run(40, hr=112)                            # warm-up ends: coach takes it back at 3.0
        self.assertEqual(s.c.phase, "steady")
        s.run(10, hr=115)
        self.assertEqual(s.c.mode, "auto")

    def test_pause_holds_clock_and_resume_puts_speed_back(self):
        s = warmed().run(30, hr=115)
        clock = s.c.belt_s
        s.run(60, hr=100, moving=False)
        self.assertEqual(s.c.belt_s, clock)
        self.assertEqual(s.c.mode, "auto")
        s.mph = 0.5                                  # GO again: belt restarts at 0.5
        s.run(4, hr=115)
        self.assertEqual(s.mph, 4.0)
        self.assertEqual(s.c.mode, "auto")

    def test_stop_is_hands_off(self):
        s = warmed()
        s.c.stop("stopped from the tray")
        n = len(s.sent)
        s.run(100, hr=150)
        self.assertEqual(len(s.sent), n)


class Strap(unittest.TestCase):
    def test_dropout_holds_however_long(self):
        # freeze the speed while the strap is missing beats (it used to drop to a walk after 30 s)
        s = warmed().run(5, hr=115)
        s.run(25, hr=None, gap=15)
        self.assertEqual(s.mph, 4.0)
        s.run(5, hr=None, gap=31)
        self.assertEqual(s.mph, 4.0)
        s.run(120, hr=None, gap=150)
        self.assertEqual(s.mph, 4.0)

    def test_no_strap_still_warms_up_and_climbs(self):
        s = Sim().run(1205, hr=None, gap=None)          # warm-up runs the full 5 min
        self.assertEqual([x[1:] for x in s.sent], [("incline", 0.5), ("incline", 0.0), ("speed", 4.0), ("incline", 15), ("speed", 2.0)])

    def test_guidance_sends_nothing(self):
        s = Sim(guidance=True).run(61, hr=112).run(100, hr=125, a1=0.6)
        self.assertEqual(s.sent, [])
        self.assertLess(s.c.target_mph, 4.0)

    def test_refused_command_switches_to_guidance(self):
        c = EasyCoach(CFG, 0.0)
        c.failed("control not permitted")
        self.assertEqual(c.mode, "guidance")


class Link(unittest.TestCase):
    """One Set Speed in the climb gets no reply within 3 s (the belt did obey); a listener calling failed()
    that leaves the coach in guidance for the rest of the workout would send the runner to the console
    to press keys. A missed reply or a refusal is transient: the coach checks the belt, retries, and keeps
    retrying; guidance shows only while failures persist. (Goal 1: a coach that stops driving sends the runner
    to the console or the laptop.)"""

    def run_failing(self, s, secs, hr, fail, belt_moves):
        """Like Sim.run, but a command for which fail(t, action) is true raises in the listener:
        failed() is called as the listener calls it, and the belt obeys only if belt_moves."""
        for _ in range(int(secs)):
            acts = s.c.tick(s.t, s.mph, s.inc, True, hr, None, False, 0.5, hr, None, 2.0, 0.0)
            for a in acts:
                if a[0] not in ("speed", "incline") or s.c.mode != "auto":
                    continue
                s.sent.append((s.t, *a))
                if fail(s.t, a):
                    s.c.failed("speed 3.0 TimeoutError: no reply")
                    if not belt_moves:
                        continue
                if a[0] == "speed":
                    s.mph = a[1]
                else:
                    s.inc = a[1]
            s.t += 1
        return s

    def climbing(self):
        s = warmed(hr=112).run(905, hr=112)      # climb starts 900 s after warm-up (61 s)
        self.assertEqual(s.c.phase, "climb")
        return s

    def test_missed_reply_belt_obeyed_coach_keeps_steering(self):
        s = self.climbing()
        t_fail = s.t + 10
        once = {"done": False}
        def fail(t, a):
            if t >= t_fail and a[0] == "speed" and not once["done"]:
                once["done"] = True
                return True
            return False
        self.run_failing(s, 40, 105, fail, belt_moves=True)   # heart under target: the coach raises
        self.run_failing(s, 60, 125, fail, belt_moves=True)   # then over it: the coach must still be slowing
        self.assertTrue(once["done"])
        self.assertEqual(s.c.mode, "auto")
        later = [x for x in s.sent if x[0] > t_fail + 60 and x[1] == "speed"]
        self.assertTrue(later, "still steering 60 s after the missed reply")

    def test_refused_and_belt_did_not_move_retries(self):
        s = self.climbing()
        t_fail = s.t + 10
        n = {"fails": 0}
        def fail(t, a):
            if t >= t_fail and n["fails"] < 2:
                n["fails"] += 1
                return True
            return False
        self.run_failing(s, 120, 105, fail, belt_moves=False)
        self.assertEqual(n["fails"], 2)
        self.assertEqual(s.c.mode, "auto")
        self.assertTrue([x for x in s.sent if x[0] > t_fail + 60 and x[1] == "speed"])
        self.assertGreaterEqual(s.c.cmd_failed, 2)
        self.assertGreaterEqual(s.c.cmd_retries, 1)

    def test_persistent_failure_keeps_retrying_and_shows_guidance_meanwhile(self):
        s = self.climbing()
        t_fail = s.t
        self.run_failing(s, 600, 105, lambda t, a: True, belt_moves=False)
        self.assertEqual(s.c.mode, "guidance")              # screen shows the arrow while it can't send
        tries = [x[0] for x in s.sent if x[0] > t_fail + 120]
        self.assertTrue(tries, "never gives up")
        gaps = [b - a for a, b in zip(tries, tries[1:]) if b - a > 2]
        self.assertTrue(gaps and max(gaps) <= 35, gaps)    # a retry at least every ~30 s
        s2 = s                                               # the treadmill answers again: auto at the next retry
        self.run_failing(s2, 40, 105, lambda t, a: False, belt_moves=True)
        self.assertEqual(s2.c.mode, "auto")

    def test_guidance_from_the_start_never_sends(self):
        s = Sim(guidance=True).run(61, hr=112).run(300, hr=125, a1=0.6)
        self.assertEqual(s.sent, [])


class Start(unittest.TestCase):
    def test_first_target_from_last_workout_or_config(self):
        self.assertEqual(EasyCoach(CFG, 0).target(), 115)
        self.assertEqual(EasyCoach(CFG, 0, threshold=130).target(), 125)

    def test_alpha1_not_used_during_warmup(self):
        s = Sim().run(55, hr=105, a1=0.6)
        self.assertIsNone(s.c.a1_med)


class Screen(unittest.TestCase):
    def test_graph_keeps_10_minutes_every_5_s(self):
        s = warmed().run(900, hr=115, a1=1.0)
        g = s.c.view(s.t)["graph"]
        self.assertLessEqual(g[-1][0] - g[0][0], 600)
        self.assertGreaterEqual(g[-1][0] - g[0][0], 590)
        self.assertTrue(all(b[0] - a[0] == 5 for a, b in zip(g, g[1:])))
        self.assertTrue(all(p[2] is not None for p in g))           # target known after warm-up
        imp = [p[3] for p in g if p[3] is not None]
        self.assertTrue(imp)
        self.assertAlmostEqual(imp[-1], 115 + (1.0 - 0.85) / 0.03, places=0)   # heart alpha1 asks for

    def test_graph_has_no_target_in_warmup(self):
        s = Sim().run(40, hr=95)
        g = s.c.view(s.t)["graph"]
        self.assertTrue(g and all(p[2] is None for p in g))

    def test_raw_alpha1_shown_before_the_coach_uses_it(self):
        s = Sim().run(55, hr=105, a1=1.7)                 # warm-up: not used, but shown
        v = s.c.view(s.t)
        self.assertEqual(v["a1_raw"], 1.7)
        self.assertIsNone(v["a1_smooth"])

    def test_restart_keeps_the_graph(self):
        s = warmed().run(200, hr=115, a1=1.0)
        snap = json.loads(json.dumps(s.c.snapshot(s.t)))
        c = EasyCoach(CFG, 0.0)
        c.restore(snap, s.t + 10)
        self.assertEqual(c.view(s.t + 10)["graph"][-1], s.c.history[-1])

    def test_view_has_what_the_screen_needs(self):
        s = warmed().run(30, hr=115)
        v = s.c.view(s.t)
        for k in ("phase", "clock_s", "total_s", "target_hr", "aim_lo", "aim_hi", "timeline",
                  "next", "next_check_s", "a1_med", "last_dir"):
            self.assertIn(k, v)
        self.assertTrue(v["next"].startswith("Climb 15% in"))


if __name__ == "__main__":
    unittest.main()


class Steps(unittest.TestCase):
    """Speed steps: fixed speeds after warm-up, no steering, then normal."""
    STEPS = [(180, 3.5), (180, 4.5), (180, 5.5)]

    def sim(self):
        s = Sim()
        s.c = EasyCoach(CFG, 0.0, steps=self.STEPS)
        return s

    def test_fixed_speeds_in_order_then_steering(self):
        s = self.sim().run(61, hr=112)                # warm-up ends at 60 s
        self.assertEqual(s.c.phase, "steps")
        s.run(200, hr=150)                            # heart far over target: no steering during steps
        speeds = [x for x in s.speeds() if x != 4.0]
        self.assertEqual(speeds[:2], [3.5, 4.5])
        s.run(180, hr=150)
        self.assertIn(5.5, s.speeds())
        self.assertEqual(s.c.phase, "steps")
        s.run(200, hr=150)                            # steps over at 600 s: steering slows the belt
        self.assertEqual(s.c.phase, "steady")
        self.assertTrue(s.c.steps_done)
        self.assertLess(s.mph, 5.5)

    def test_big_step_counts_down(self):
        s = self.sim().run(61, hr=112).run(181, hr=120)   # 3.5 -> 4.5 is +1.0 mph: countdown first
        self.assertIn("countdown", s.c.view(s.t))

    def test_climb_comes_at_the_usual_time(self):
        s = self.sim().run(61, hr=112).run(960 - 61 + 5, hr=125)
        self.assertEqual(s.c.phase, "climb")

    def test_screen_says_what_is_next(self):
        s = self.sim().run(61, hr=112).run(30, hr=120)
        v = s.c.view(s.t)
        self.assertTrue(v["next"].startswith("Step 1 of 3 · 4.5 mph in"), v["next"])
        self.assertEqual([x[0] for x in v["timeline"]][:3], ["Warm-up", "Steps", "Steady"])

    def test_no_steps_unless_asked(self):
        s = Sim().run(61, hr=112)
        self.assertEqual(s.c.phase, "steady")


class Commands(unittest.TestCase):
    """Live commands from an outside operator (a command file read by the listener -> coach.command)."""

    def steady(self, hr=115):
        return warmed(hr=hr).run(30, hr=hr)       # past warm-up, steering at target 115, belt 4.0

    def test_target_sets_now_and_alpha1_waits(self):
        s = self.steady()
        ok, msg = s.c.command("target", "130", s.t)
        self.assertTrue(ok, msg)
        self.assertEqual(s.c.target(), 130)
        v = s.c.view(s.t)
        self.assertEqual(v["banner"], {"text": "Claude: target 130", "dir": "claude"})
        s.run(240, hr=130, a1=1.3)                # alpha1 high would lift the target: frozen for 5 min
        self.assertEqual(s.c.target(), 130)
        s.run(180, hr=130, a1=1.3)                # after 5 min alpha1 steers it again
        self.assertGreater(s.c.target(), 130)

    def test_target_minutes(self):
        s = self.steady()
        s.c.command("target", "125", s.t, mins=1)
        s.run(150, hr=125, a1=1.3)
        self.assertGreater(s.c.target(), 125)

    def test_speed_counts_down_then_steering_carries_on(self):
        s = self.steady()
        ok, _ = s.c.command("speed", "5.0", s.t)
        self.assertTrue(ok)
        s.run(1, hr=115)
        self.assertIn("countdown", s.c.view(s.t))  # +1.0 mph: the usual countdown first
        s.run(4, hr=115)
        self.assertEqual(s.mph, 5.0)
        n = len(s.sent)
        s.run(120, hr=135)                        # heart well over target: steering slows from 5.0
        self.assertLess(s.mph, 5.0)
        self.assertGreater(len(s.sent), n)

    def test_small_speed_goes_straight_out(self):
        s = self.steady()
        s.c.command("speed", "4.3", s.t)
        s.run(1, hr=115)
        self.assertEqual(s.sent[-1][1:], ("speed", 4.3))

    def test_speed_refused_when_unsafe(self):
        s = self.steady()
        self.assertFalse(s.c.command("speed", "8.5", s.t)[0])
        self.assertFalse(s.c.command("speed", "fast", s.t)[0])
        s.run(2, hr=115, moving=False)
        ok, msg = s.c.command("speed", "4.0", s.t)
        self.assertFalse(ok)
        self.assertIn("isn't moving", msg)

    def test_hold_and_resume(self):
        s = self.steady()
        self.assertTrue(s.c.command("hold", None, s.t)[0])
        n = len(s.sent)
        s.run(120, hr=140)                        # heart far over: no steering while held
        self.assertEqual(len(s.sent), n)
        self.assertTrue(s.c.view(s.t)["next"].startswith("Speed held by Claude"))
        s.c.command("resume", None, s.t)
        s.run(30, hr=140)
        self.assertLess(s.mph, 4.0)

    def test_hold_keeps_the_plan(self):
        s = self.steady()
        s.c.command("hold", None, s.t)
        s.run(960 - s.t + 5, hr=115)
        self.assertEqual(s.c.phase, "climb")
        self.assertEqual(s.inc, 15)

    def test_aim(self):
        s = self.steady()
        self.assertTrue(s.c.command("aim", "0.8", s.t)[0])
        self.assertEqual(s.c.p["a1_target"], 0.8)
        self.assertFalse(s.c.command("aim", "2", s.t)[0])
        self.assertEqual(CFG["easy_day"]["a1_target"], 0.85)   # the shared settings aren't touched

    def test_steps_off_mid_steps(self):
        s = Sim()
        s.c = EasyCoach(CFG, 0.0, steps=Steps.STEPS)
        s.run(61, hr=112).run(100, hr=120)
        self.assertEqual(s.c.phase, "steps")
        ok, _ = s.c.command("steps", "off", s.t)
        self.assertTrue(ok)
        self.assertEqual(s.c.phase, "steady")
        self.assertTrue(s.c.steps_cancelled)
        self.assertFalse(s.c.steps_done)          # steps_next_jog stays: they run next workout
        s.run(60, hr=140)
        self.assertLess(s.mph, 3.5)               # steering now

    def test_steps_off_before_they_start(self):
        s = Sim()
        s.c = EasyCoach(CFG, 0.0, steps=Steps.STEPS)
        s.run(30, hr=100)
        self.assertTrue(s.c.command("steps", "off", s.t)[0])
        s.run(40, hr=112)
        self.assertEqual(s.c.phase, "steady")

    def test_coach_off(self):
        s = self.steady()
        self.assertTrue(s.c.command("coach", "off", s.t)[0])
        n = len(s.sent)
        s.run(60, hr=150)
        self.assertEqual(s.c.mode, "done")
        self.assertEqual(len(s.sent), n)
        self.assertFalse(s.c.command("target", "120", s.t)[0])

    def test_unknown_and_bad(self):
        s = self.steady()
        self.assertFalse(s.c.command("dance", None, s.t)[0])
        self.assertFalse(s.c.command("target", "abc", s.t)[0])
        self.assertFalse(s.c.command("target", "300", s.t)[0])
        self.assertEqual(s.c.target(), 115)

    def test_hold_survives_a_listener_restart(self):
        s = self.steady()
        s.c.command("hold", None, s.t)
        snap = json.loads(json.dumps(s.c.snapshot(s.t)))
        c2 = EasyCoach(CFG, s.t + 3)
        c2.restore(snap, s.t + 3)
        self.assertTrue(c2.held)

    def test_hiit_target_in_interval(self):
        from hiit import HiitCoach
        c = HiitCoach(CFG, 0.0)
        c.phase, c.mode = "interval", "auto"
        ok, _ = c.command("target", "150", 0.0)
        self.assertTrue(ok)
        self.assertEqual(c.steer_target(), 150)


class Tests(unittest.TestCase):
    """One-shot test protocols (coach-state.json test_next_jog): steady hold after warm-up, incline step at the climb."""

    def test_steady_hold(self):
        s = Sim()
        s.c = EasyCoach(CFG, 0.0, steps=[(600, 4.5)], steps_label="Steady hold")
        s.run(61, hr=112).run(30, hr=150)          # heart far over: no steering during the hold
        self.assertEqual(s.c.phase, "steps")
        self.assertEqual(s.mph, 4.5)
        v = s.c.view(s.t)
        self.assertEqual(v["phase_word"], "STEADY HOLD")
        self.assertTrue(v["next"].startswith("Steady hold: 4.5 mph\nSteering resumes in"), v["next"])
        self.assertEqual([x[0] for x in v["timeline"]][:3], ["Warm-up", "Hold", "Steady"])
        s.run(600, hr=150)
        self.assertEqual(s.c.phase, "steady")
        self.assertTrue(s.c.steps_done)
        self.assertLess(s.mph, 4.5)

    def test_incline_step(self):
        s = Sim(climb_ratio=0.5)
        s.c = EasyCoach(CFG, 0.0, climb_ratio=0.5, climb_hold_s=240)
        s.run(61, hr=110).run(960 - 61 + 10, hr=115)
        self.assertEqual(s.c.phase, "climb")
        climb_mph = s.mph
        s.run(200, hr=140)                         # heart far over: speed stays during the test
        self.assertEqual(s.mph, climb_mph)
        v = s.c.view(s.t)
        self.assertEqual(v["phase_word"], "CLIMB TEST")
        self.assertIn("Incline test: speed fixed", v["next"])
        s.run(80, hr=140)                          # test over: steering slows the belt
        self.assertLess(s.mph, climb_mph)
        self.assertTrue(s.c.climb_test_done)
        self.assertNotIn("phase_word", s.c.view(s.t))

    def test_no_tests_by_default(self):
        s = Sim().run(61, hr=110).run(960 - 61 + 10, hr=115).run(60, hr=140)
        self.assertFalse(s.c.climb_testing())
        self.assertFalse(s.c.climb_test_done)


class Transition(unittest.TestCase):
    """A flat -> climb switch with a climb/flat speed ratio that is too low (0.5) sends the speed down too far;
    the heart dips, the PI chases it up and the heart overshoots. A made-up heart (sim_coach.ClimbBody) at the
    switch: the coach must land near the right speed and not chase the transient."""

    def climb_switch(self, ratio=None, cfg=None, seed=1):
        import copy
        import sim_coach
        c = copy.deepcopy(cfg or CFG)
        c["easy_day"].update({"a1_slope": 0.02, "a1_tau_s": 180, "ki": 0.003, "kp": 0.12, "pi_deadband_mph": 0.2,
                              "warmup_max_s": 300, "steady_s": 900})
        coach_ = EasyCoach(c, 0.0, threshold=138.0, climb_ratio=ratio)
        body = sim_coach.ClimbBody(hr=110.0, t0_min=0.0, seed=seed)
        # warm-up and the flat part: a target around 130 at about 3.7 mph
        tr, mph, inc = sim_coach.transition(coach_, body, 0.5, 0.0, 1500, 0)
        t_sw = next(r[0] for r in tr if r[4] == "climb")
        return sim_coach.switch_score(tr, t_sw), tr, t_sw

    def mean_score(self, ratio):
        import statistics
        res = [self.climb_switch(ratio=ratio, seed=k)[0] for k in range(1, 7)]
        return statistics.mean(r[0] for r in res), statistics.mean(r[1] for r in res)

    def test_oscillation_is_reproduced_with_a_low_ratio(self):
        swing, rev = self.mean_score(0.5)
        self.assertGreaterEqual(swing, 7)              # the dip after the switch and the climb back

    def test_ratio_learned_from_the_numbers_even_in_guidance(self):
        c = EasyCoach(CFG, 0.0)
        c.mode = "guidance"
        # made-up numbers: flat 4.0 mph at heart 130 around minute 19.5; climb 2.8 mph at heart 130 around minute 33.5
        c.part_log = [(1080 + i, "steady", 4.0, 130) for i in range(180)] + \
                     [(1200 + i, "climb", 2.8, 130) for i in range(840)]
        r = c._settled_ratio()
        self.assertIsNotNone(r)
        self.assertTrue(0.70 <= r <= 0.80, r)

    def test_learned_ratio_lands_without_chasing(self):
        old_swing, old_rev = self.mean_score(0.5)
        swing, rev = self.mean_score(0.72)
        self.assertLessEqual(swing, old_swing / 2)    # the swing at least halves
        self.assertLessEqual(rev, old_rev)


class StartTarget(unittest.TestCase):
    def test_median_of_the_last_three_ends(self):
        import coach
        self.assertEqual(coach.start_threshold([125, 135, 120]), 130.0)     # target 125, not 120 or 135
        self.assertEqual(coach.start_threshold([120]), 125.0)
        self.assertIsNone(coach.start_threshold([]))
        self.assertEqual(coach.start_threshold([150, 128, 126, 135, 124]), 131.0)   # only the last 3 count


class ScorecardRunner(unittest.TestCase):
    """The scorecard's closed loop (scorecard_suite.closed, on sim_coach.ExampleRunner) with the settings in
    coaching.example.json."""

    def test_settings_do_not_dither(self):
        """Speed reversals (a change back within 60 s) per 10 min, and the share of time the heart is within
        2 bpm of the target, over a few seeds."""
        import os
        import scorecard_suite as S
        here = os.path.dirname(os.path.abspath(__file__))
        example = json.load(open(os.path.join(here, "coaching.example.json")))["easy_day"]
        r = [S.closed(s, cfg_over=example) for s in (1, 2, 3, 4, 5, 6)]
        rev = sum(x["g2_speed_reversals_per_10min"] for x in r) / len(r)
        h2 = sum(x["g2_heart_within_2"] for x in r) / len(r)
        self.assertLess(rev, 7.0)
        self.assertGreater(h2, 0.86)


class EarlyFeedForward(unittest.TestCase):
    """Early in a workout alpha1's 0.85 point can sit under the day's level until belt minute early_ff_full_min and
    be back by early_ff_end_min. easy_day early_ff_bpm: the target follows that path; alpha1 moves the day's
    level (thr) on top, and what is saved for the next workout is the level."""
    FF = {"early_ff_bpm": 10, "early_ff_full_min": 5.0, "early_ff_end_min": 15.0}

    def sim(self, **over):
        cfg = json.loads(json.dumps(CFG))
        cfg["easy_day"].update(self.FF, **over)
        return Sim(threshold=135, cfg=cfg)       # day level: target 130

    def test_target_follows_the_early_path_then_the_level(self):
        s = self.sim()
        s.run(60, hr=100)
        self.assertEqual(s.c.target(), 120)       # 130 - 10 until minute 5
        s.run(5 * 60, hr=120)                     # belt minute 6
        self.assertEqual(s.c.target(), 130 - round(10 * (15.0 - 6) / 10))
        s.run(9 * 60, hr=125)                     # minute 15: the dip is over
        self.assertEqual(s.c.target(), 130)
        self.assertEqual(round(s.c.thr - 5), 130)

    def test_warm_up_ends_at_the_lowered_target(self):
        s = self.sim()
        s.run(61, hr=116)                         # lowered target 120 -> warm-up ends at heart 115 (125 - 10)
        self.assertNotEqual(s.c.phase, "warmup")
        s2 = Sim(threshold=135)                   # without the feed-forward: still warming up at 116
        s2.run(61, hr=116)
        self.assertEqual(s2.c.phase, "warmup")

    def test_off_by_default(self):
        s = Sim(threshold=135)
        s.run(60, hr=100)
        self.assertEqual(s.c.target(), 130)

    def test_outside_target_is_what_the_screen_shows(self):
        s = self.sim()
        s.run(200, hr=120)
        ok, _ = s.c.command("target", 125, s.t)
        self.assertTrue(ok)
        self.assertEqual(s.c.target(), 125)

    def test_screen_does_not_explain_the_ramp(self):
        """No 'Target rising to N by minute 14' line: it explains nothing to the runner."""
        s = self.sim()
        s.run(200, hr=120)
        self.assertEqual(s.c.phase, "steady")
        self.assertNotIn("Target rising", s.c.view(s.t)["next"])
        self.assertNotIn("\n", s.c.view(s.t)["next"])

    def test_hiit_unaffected(self):
        from hiit import HiitCoach
        cfg = json.loads(json.dumps(CFG))
        cfg["easy_day"].update(self.FF)
        cfg["hiit_day"] = {}
        h = HiitCoach.__new__(HiitCoach)
        h.p, h.belt_s = {**cfg["easy_day"]}, 120.0
        self.assertEqual(h._ff(), 0.0)


class ClimbRatioLearning(unittest.TestCase):
    """The next climb starts at the mean of the last 3 learned climb/flat ratios, not the last one."""

    def test_mean_of_last_three(self):
        import coach
        self.assertEqual(coach.next_climb_ratio([0.70, 0.80, 0.72]), 0.74)
        self.assertEqual(coach.next_climb_ratio([0.65, 0.70, 0.80, 0.72]), 0.74)
        self.assertEqual(coach.next_climb_ratio([0.72]), 0.72)
        self.assertIsNone(coach.next_climb_ratio([]))
        self.assertIsNone(coach.next_climb_ratio(None))


class WarmLevel(unittest.TestCase):
    """How high the heart runs for the belt's speed in the first 2.5 minutes predicts the day's 0.85 point.
    easy_day warm_level (made-up example numbers here): at s_at the day's level moves by
    w x (point + 5 - start level)."""
    W = {"s_at": 150, "a": 100.0, "b": 0.5, "b0": 15.0, "tau_up": 60.0, "tau_down": 180.0, "drift": 0.5, "w": 0.7}

    def coach(self, thr=130, **over):
        cfg = json.loads(json.dumps(CFG))
        cfg["easy_day"].update({"warm_level": dict(self.W, **over), "warmup_min_s": 150})
        return EasyCoach(cfg, 0.0, threshold=thr)

    def drive(self, c, off, secs=200, hr_on=True):
        x, mph, xs = 75.0, 0.5, []
        for t in range(secs):
            ss = off + 15.0 * mph + 0.5 * t / 60 if mph > 0.6 else 75.0
            x += (ss - x) / (60.0 if ss > x else 180.0)
            xs = (xs + [x])[-15:]                    # the strap's heart rate is a 15-s mean
            hr = round(sum(xs) / len(xs)) if hr_on else None
            for a in c.tick(float(t), mph, 0.0, True, hr, None, False, 0.5 if hr_on else None):
                if a[0] == "speed":
                    mph = a[1]
        return c

    def test_high_heart_day_raises_the_level(self):
        c = self.drive(self.coach(), off=72.0)
        self.assertAlmostEqual(c.warm_level["level"], 72.0, delta=1.0)
        point = 100.0 + 0.5 * c.warm_level["level"]
        self.assertAlmostEqual(c.thr, 130 + 0.7 * (point + 5 - 130), delta=0.6)
        self.assertGreater(c.thr, 130)

    def test_low_heart_day_lowers_it(self):
        c = self.drive(self.coach(thr=135), off=50.0)   # start level 130, this heart says ~125
        self.assertLess(c.thr, 132)

    def test_warm_up_holds_until_the_fit(self):
        c = self.drive(self.coach(), off=72.0, secs=140)
        self.assertEqual(c.phase, "warmup")          # heart is past warm-up end, but the fit needs 150 s of 4.0 mph

    def test_no_strap_keeps_the_start(self):
        c = self.drive(self.coach(), off=72.0, hr_on=False)
        self.assertIsNone(c.warm_level)
        self.assertEqual(c.thr, 130)

    def test_off_without_config(self):
        c = EasyCoach(CFG, 0.0, threshold=130)
        self.drive(c, off=72.0)
        self.assertIsNone(c.warm_level)


class ExampleSettings(unittest.TestCase):
    """coaching.example.json carries every key the code has a default for."""

    def test_has_every_key(self):
        import os
        import coach
        import hiit
        import ramp
        here = os.path.dirname(os.path.abspath(__file__))
        ex = json.load(open(os.path.join(here, "coaching.example.json")))
        for part, defaults in (("easy_day", coach.DEFAULTS), ("hiit_day", hiit.HIIT_DEFAULTS), ("ramp", ramp.RAMP_DEFAULTS)):
            self.assertEqual(sorted(set(defaults) - set(ex[part])), [], part)
        for k in ("a1_aet", "a1_easy_low", "a1_easy_high", "easy_min_mph", "eval_every_s", "warmup_s",
                  "dropout_warn_s", "artifact_amber_pct", "artifact_red_pct"):
            self.assertIn(k, ex)
