"""Max test rules (ramp.py) and how it is chosen (chooser.py). python3 -m unittest test_ramp"""
import datetime
import os
import re
import unittest

import chooser as C
import ramp as R
from ramp import RampCoach
from test_coach import CFG

HERE = os.path.dirname(os.path.abspath(__file__))
DAYS = [datetime.date(2030, 1, 1) + datetime.timedelta(days=d) for d in range(14)]   # two full weeks


class RSim:
    """Runs the Max test coach once a second against a belt that obeys at once. hr(t) -> bpm or None
    (None = the strap is silent); console(sim) may change sim.mph / sim.inc like a console key."""

    def __init__(self, cfg=None, hr=None, console=None):
        self.t, self.mph, self.inc = 0.0, 0.5, 0.0
        self.c = RampCoach(cfg or CFG, 0.0)
        self.hr = hr or (lambda t: 140)
        self.console = console
        self.sent = []

    def run(self, secs, moving=True):
        for _ in range(int(secs)):
            if self.console:
                self.console(self)
            h = self.hr(self.t)
            acts = self.c.tick(self.t, self.mph if moving else 0.0, self.inc, moving, h, None, False,
                               None if h is None else 0.5, None, None, None, None, hr5=h)
            for a in acts:
                if a[0] in ("speed", "incline"):
                    self.sent.append((self.t, *a))
                    if a[0] == "speed":
                        self.mph = a[1]
                    else:
                        self.inc = a[1]
            self.t += 1
        return self


def at_s(sent, t):
    return [x[1:] for x in sent if x[0] == t]


class Schedule(unittest.TestCase):
    def test_warmup_then_ramp_minute_by_minute(self):
        s = RSim().run(1500)
        speeds = [(t, v) for t, k, v in s.sent if k == "speed"]
        incs = [(t, v) for t, k, v in s.sent if k == "incline"][2:]   # [0:2]: level the deck at the start (0.5, 0)
        # warm-up: 4.0 once the 3-s countdown ran, 6.0 for the last 30 s (480 - 30 = 450)
        self.assertEqual(speeds[:2], [(3, 4.0), (450, 6.0)])
        # ramp: 1% at 8:00, then +1% at every full minute up to 15% at 22:00
        self.assertEqual(incs[:3], [(480, 1.0), (540, 2.0), (600, 3.0)])
        self.assertEqual([v for t, v in incs], [float(i) for i in range(1, 16)])
        self.assertEqual([t for t, v in incs], [480 + 60 * i for i in range(15)])
        # then +0.3 mph at each full minute with the incline held at 15%
        self.assertEqual(speeds[2:], [(1380, 6.3), (1440, 6.6), (1500, 6.9)][:len(speeds) - 2])
        self.assertEqual(at_s(s.sent, 1380), [("speed", 6.3)])
        self.assertEqual(s.inc, 15.0)
        self.assertEqual(s.c.phase, "ramp")

    def test_stage_function(self):
        r = R.settings({})
        self.assertEqual(R.stage_at(0, r), (6.0, 1.0))
        self.assertEqual(R.stage_at(14, r), (6.0, 15.0))
        self.assertEqual(R.stage_at(15, r), (6.3, 15.0))
        self.assertEqual(R.stage_at(16, r), (6.6, 15.0))
        self.assertEqual(R.stage_at(100, r), (8.0, 15.0))     # at the cap it holds

    def test_cap_holds_at_8_mph(self):
        cfg = {**CFG, "ramp": {"timeout_s": 3600}}
        s = RSim(cfg).run(3000)
        speeds = [v for t, k, v in s.sent if k == "speed"]
        self.assertEqual(max(speeds), 8.0)
        self.assertEqual(speeds[-1], 8.0)
        self.assertEqual(speeds.count(8.0), 1)               # reached once, then held: no more speed commands
        self.assertEqual(s.c.phase, "ramp")

    def test_nothing_above_the_guards_even_if_the_config_asks(self):
        cfg = {**CFG, "ramp": {"timeout_s": 3600, "max_mph": 12.0, "max_incline": 25.0, "ramp_mph": 11.0,
                               "pickup_mph": 10.0, "warmup_mph": 9.0, "mph_step": 3.0}}
        s = RSim(cfg).run(3000)
        self.assertTrue(s.sent)
        for t, k, v in s.sent:
            self.assertLessEqual(v, 8.0 if k == "speed" else 15.0, (t, k, v))
            self.assertGreaterEqual(v, 0.0)

    def test_guard_numbers_match_capture_all(self):
        src = open(os.path.join(HERE, "capture_all.py")).read()
        mph, inc = re.search(r"MAX_MPH, MAX_INCLINE = ([\d.]+), ([\d.]+)", src).groups()
        self.assertEqual((R.CMD_MAX_MPH, R.MAX_INCLINE), (float(mph), float(inc)))

    def test_cues_come_before_each_step(self):
        s = RSim()
        s.run(478)
        v = s.c.view(s.t)
        self.assertEqual((v["countdown"]["text"], v["countdown"]["n"]), ("Incline to 1%", 2))   # the listener beeps it
        s.run(1)
        self.assertEqual(s.c.view(s.t)["countdown"]["n"], 1)
        s.run(2)
        self.assertEqual(at_s(s.sent, 480), [("incline", 1.0)])

    def test_screen_text(self):
        s = RSim().run(1)
        v = s.c.view(s.t)
        self.assertEqual(v["kind"], "ramp")
        self.assertEqual(v["banner"]["text"], "No handrails. Stop for chest pain or dizziness")
        self.assertLessEqual(len(v["banner"]["text"]), 50)                  # longer is cut off on the screen
        self.assertEqual(v["next"].split("\n")[0], "Max test")
        s.run(600)
        v = s.c.view(s.t)
        self.assertEqual(v["next"], "Minute 3 · 6.0 mph · 3%\nNext: 4% in 1:00")
        self.assertNotIn("banner", v)                                       # shown once, at the start


class Endings(unittest.TestCase):
    def after_end(self, s, secs=900):
        """Nothing is sent, ever, once the test has ended."""
        n = len(s.sent)
        s.run(secs)
        self.assertEqual(s.sent[n:], [])
        self.assertEqual(s.c.phase, "ended")

    def test_belt_stopped_sends_nothing(self):
        s = RSim().run(700)
        n = len(s.sent)
        s.run(1, moving=False)
        self.assertEqual((s.c.phase, s.c.mode, s.c.stop_reason), ("ended", "done", "Belt stopped"))
        s.run(2000)                       # the belt running again later (a new START) changes nothing
        self.assertEqual(len(s.sent), n)

    def test_console_lowers_speed_in_the_ramp(self):
        def console(sim):
            if sim.t == 700:
                sim.mph = 5.5
        s = RSim(console=console).run(800)
        late = [x for x in s.sent if x[0] >= 700]
        self.assertEqual(late, [(s.sent[-1][0], "incline", 0.0)])           # incline 0 once, no speed
        self.assertTrue(700 <= late[0][0] <= 701)        # seen on the very next reading
        self.assertEqual(s.c.phase, "ended")
        self.assertIn("test over", s.c.stop_reason)
        self.after_end(s)
        self.assertEqual(s.mph, 5.5)                                        # the runner's speed was never touched

    def test_console_raises_speed_or_changes_incline_also_ends_it(self):
        s = RSim(console=lambda sim: setattr(sim, "mph", 6.5) if sim.t == 700 else None).run(760)
        self.assertEqual([x[1:] for x in s.sent if x[0] >= 700], [("incline", 0.0)])
        s = RSim(console=lambda sim: setattr(sim, "inc", sim.inc - 1.0) if sim.t == 700 else None).run(760)
        self.assertEqual([x[1:] for x in s.sent if x[0] >= 700], [("incline", 0.0)])
        self.assertEqual(s.c.phase, "ended")

    def test_console_lowers_speed_during_warmup_cancels_and_hands_off(self):
        s = RSim(console=lambda sim: setattr(sim, "mph", 3.5) if sim.t == 100 else None).run(110)
        self.assertEqual(s.sent, [(3, "incline", 0.5), (3, "incline", 0.0), (3, "speed", 4.0)])
        self.assertEqual(s.c.phase, "ended")
        self.assertIn("cancelled", s.c.stop_reason)
        self.after_end(s)

    def test_small_belt_lag_is_not_a_takeover(self):
        s = RSim().run(700)
        self.assertEqual(s.c.phase, "ramp")      # the belt following every command at once never trips it

    def test_strap_missing_over_10_s_aborts_to_2_mph_and_flat(self):
        s = RSim(hr=lambda t: None if t >= 700 else 150).run(720)
        late = [x for x in s.sent if x[0] >= 700]
        self.assertEqual([x[1:] for x in late], [("speed", 2.0), ("incline", 0.0)])
        self.assertTrue(710 < late[0][0] <= 712, late)        # more than 10 s without a beat
        self.assertEqual((s.mph, s.inc), (2.0, 0.0))
        self.after_end(s)

    def test_no_strap_in_the_warmup_cancels_before_the_fast_part(self):
        s = RSim(hr=lambda t: None).run(1500)
        self.assertEqual([(k, v) for t, k, v in s.sent], [("incline", 0.5), ("incline", 0.0), ("speed", 4.0)])   # never 6.0, no incline but the start's levelling
        self.assertEqual(s.c.phase, "ended")
        self.assertIn("No heartbeat", s.c.stop_reason)

    def test_strap_back_within_10_s_does_not_abort(self):
        s = RSim(hr=lambda t: None if 700 <= t < 709 else 150).run(900)
        self.assertEqual(s.c.phase, "ramp")
        self.assertTrue(s.inc > 3)

    def test_strap_gap_value_counts_too(self):
        c, t = RampCoach(CFG, 0.0), 0.0
        mph, inc = 0.5, 0.0
        out = []
        while t < 760:
            gap = 12.0 if t >= 700 else 0.5
            for a in c.tick(t, mph, inc, True, None if gap > 10 else 150, None, False, gap, hr5=None):
                if a[0] == "speed":
                    mph = a[1]
                elif a[0] == "incline":
                    inc = a[1]
                if a[0] in ("speed", "incline") and t >= 700:
                    out.append(a)
            t += 1
        self.assertEqual(out, [("speed", 2.0), ("incline", 0.0)])

    def test_timeout_after_20_minutes_of_ramp(self):
        cfg = {**CFG, "ramp": {"timeout_s": 600}}
        s = RSim(cfg).run(1100)
        self.assertEqual([x for x in s.sent if x[0] >= 1080][:2], [(1080, "speed", 2.0), (1080, "incline", 0.0)])
        self.assertIn("Time limit", s.c.stop_reason)
        self.after_end(s)
        # and the default is 20 minutes: the ramp phase of the default run stops at 8:00 + 20:00
        s = RSim(hr=lambda t: 150).run(1700)
        self.assertEqual((s.c.phase, round(s.c.ramp_s())), ("ended", 1200))
        self.assertEqual(at_s(s.sent, 1680), [("speed", 2.0), ("incline", 0.0)])
        self.after_end(s)

    def test_a_stalled_clock_is_a_gap_not_a_catch_up(self):
        s = RSim().run(300)
        n = len(s.sent)
        s.t += 60                         # readings stalled for a minute
        s.run(5)
        self.assertEqual(s.c.phase, "ended")
        self.assertEqual(len(s.sent), n)  # in the warm-up it only lets go
        self.after_end(s)

    def test_three_failed_commands_in_a_row_end_it(self):
        """One missed reply no longer ends the test (see Link); three in a row still do."""
        s = RSim().run(500)
        for _ in range(3):
            s.c.failed("control not permitted", s.t, ("speed", 9.9))
        self.assertEqual((s.c.phase, s.c.mode), ("ended", "done"))
        self.after_end(s)


class DroppingSim(RSim):
    """The belt ignores the first `drop` commands at or after `from_t` and the coach hears a failure for
    each (the listener calls c.failed(why, now, act)); `obey`: the belt does it anyway (a missed reply)."""

    def __init__(self, from_t, drop=1, obey=False, **kw):
        super().__init__(**kw)
        self.from_t, self.drop, self.obey, self.failed_at = from_t, drop, obey, []

    def run(self, secs, moving=True):
        for _ in range(int(secs)):
            h = self.hr(self.t)
            acts = self.c.tick(self.t, self.mph if moving else 0.0, self.inc, moving, h, None, False,
                               None if h is None else 0.5, None, None, None, None, hr5=h)
            for a in acts:
                if a[0] not in ("speed", "incline"):
                    continue
                self.sent.append((self.t, *a))
                if self.t >= self.from_t and self.drop > 0:
                    self.drop -= 1
                    self.failed_at.append(self.t)
                    self.c.failed("no reply", self.t, a)
                    if not self.obey:
                        continue
                elif hasattr(self.c, "sent_ok"):
                    self.c.sent_ok()
                if a[0] == "speed":
                    self.mph = a[1]
                else:
                    self.inc = a[1]
            self.t += 1
        return self


class Link(unittest.TestCase):
    """A missed reply must not end the test: watch the belt, carry on if it obeyed anyway, retry if it didn't."""

    def test_missed_reply_belt_obeyed_carries_on(self):
        s = DroppingSim(from_t=600, obey=True).run(900)
        self.assertTrue(s.failed_at)
        self.assertEqual(s.c.phase, "ramp")
        self.assertTrue([x for x in s.sent if x[0] > s.failed_at[0] + 30], "later stages still cued")

    def test_refused_command_is_retried_and_the_test_goes_on(self):
        s = DroppingSim(from_t=600, obey=False).run(900)
        t0 = s.failed_at[0]
        first = next(x for x in s.sent if x[0] == t0)
        retry = [x for x in s.sent if t0 < x[0] <= t0 + 20 and x[1:] == first[1:]]
        self.assertTrue(retry, "the same command is sent again")
        self.assertEqual(s.c.phase, "ramp")
        self.assertTrue([x for x in s.sent if x[0] > t0 + 30], "later stages still cued")

    def test_no_live_commands(self):
        s = RSim().run(600)
        for cmd, arg in (("speed", "7.0"), ("target", "150"), ("hold", None), ("resume", None)):
            self.assertFalse(s.c.command(cmd, arg, s.t)[0])
        self.assertEqual(s.c.cmd_speed, None)
        s.run(60)
        self.assertEqual(s.c.phase, "ramp")


class Resume(unittest.TestCase):
    def restored(self, at):
        s = RSim().run(at)
        snap = s.c.snapshot(s.t)
        import json
        snap = json.loads(json.dumps(snap))         # as the listener saves and loads it
        c = RampCoach(CFG, s.t + 20)
        c.restore(snap, s.t + 20)
        return s, c

    def check(self, at, mph, inc):
        s, c = self.restored(at)
        self.assertEqual((c.phase, c.mode), ("ended", "done"))
        sent = []
        for t in range(int(s.t + 20), int(s.t + 20 + 1800)):
            sent += c.tick(float(t), mph, inc, True, 150, None, False, 0.5, hr5=150)
        self.assertEqual(sent, [])
        self.assertEqual(c.phase, "ended")

    def test_restart_mid_warmup_never_jumps_to_6(self):
        self.check(200, 4.0, 0.0)
        self.check(440, 4.0, 0.0)          # right before the pickup
        self.check(470, 6.0, 0.0)

    def test_restart_mid_ramp_never_continues(self):
        self.check(700, 6.0, 3.0)
        self.check(1500, 6.6, 15.0)

    def test_restart_before_anything_was_sent(self):
        s, c = self.restored(1)
        self.assertEqual(c.phase, "ended")
        self.assertEqual(c.tick(s.t + 21, 0.5, 0.0, True, 150, None, False, 0.5), [])

    def test_restored_run_keeps_what_was_recorded(self):
        s, c = self.restored(900)
        out = c.carry_out()
        self.assertEqual(out["stop_reason"], "Listener restarted: test over, hands off")
        self.assertEqual(out["ended_in"], "ramp")
        self.assertGreaterEqual(len(out["stages"]), 6)
        self.assertEqual(out["max_hr"], 140)

    def test_a_snapshot_with_another_shape_still_cannot_run(self):
        c = RampCoach(CFG, 0.0)
        c.restore({"phase": "warmup", "at": 0.0}, 10.0)
        self.assertEqual((c.phase, c.mode), ("ended", "done"))
        self.assertEqual(c.tick(11.0, 4.0, 0.0, True, 150, None, False, 0.5), [])


class Numbers(unittest.TestCase):
    def test_acsm(self):
        self.assertEqual(R.vo2(6.0, 15.0), 57.4)         # S = 160.93 m/min: 3.5 + 32.19 + 21.73
        self.assertEqual(R.vo2(6.0, 0.0), 35.7)
        self.assertEqual(R.vo2(8.0, 15.0), 75.4)

    def samples(self, n=200, hr=lambda t: 120 + t // 10):
        return [{"t": float(t), "mph": 6.0, "incline": 1.0 + t // 60, "hr5": hr(t)} for t in range(n)]

    def test_stages_and_max_hr(self):
        out = R.summarize(self.samples(200))
        self.assertEqual([g["minute"] for g in out["stages"]], [1, 2, 3])        # minute 4 is not complete
        self.assertEqual(out["stages"][0], {"minute": 1, "mph": 6.0, "incline": 1.0, "hr": 125})
        self.assertEqual(out["stages"][2]["incline"], 3.0)
        self.assertEqual(out["max_hr"], 139)
        self.assertEqual(out["vo2max_est"], R.vo2(6.0, 3.0))                     # the last completed minute
        self.assertIsNone(out["stop_reason"])
        self.assertEqual(R.summarize(self.samples(200), stop_reason="x", hr_peak=150)["max_hr"], 150)

    def test_nothing_completed_means_no_estimate(self):
        out = R.summarize(self.samples(40))
        self.assertEqual((out["stages"], out["vo2max_est"]), ([], None))
        self.assertEqual(R.summarize([])["max_hr"], None)

    def test_missing_heart_in_a_minute(self):
        out = R.summarize(self.samples(130, hr=lambda t: None if t < 60 else 150))
        self.assertIsNone(out["stages"][0]["hr"])
        self.assertEqual(out["stages"][1]["hr"], 150)

    def test_alpha1_thresholds(self):
        wins = [{"t": 5.0 * i, "a1": 0.9 - 0.01 * i, "hr": 130 + i, "mph": 6.0, "incline": 1 + i // 12}
                for i in range(80)]
        out = R.summarize(self.samples(10), a1_windows=wins)
        # first window under 0.75 is i = 16 (0.74); it stays under for 60 s from there
        self.assertEqual(out["a1_below_075"], {"hr": 146, "mph": 6.0, "incline": 2, "minute": 2})
        self.assertEqual(out["a1_below_050"]["hr"], 171)                          # first window under 0.5 is i = 41
        self.assertIsNone(R.summarize(self.samples(10), a1_windows=wins[:10])["a1_below_075"])

    def test_alpha1_one_low_window_is_not_enough(self):
        wins = [{"t": 5.0 * i, "a1": 0.4 if i == 3 else 0.9, "hr": 140, "mph": 6.0, "incline": 3} for i in range(40)]
        self.assertIsNone(R.summarize([], a1_windows=wins)["a1_below_050"])

    def test_simulated_test_carry_out(self):
        import sim_coach
        c, sent, tr = sim_coach.ramp_walk()
        out = c.carry_out()
        self.assertEqual(len(out["stages"]), 20)
        self.assertEqual(out["ended_in"], "ramp")
        self.assertIn("Time limit", out["stop_reason"])
        self.assertGreater(out["max_hr"], 170)
        self.assertEqual(out["vo2max_est"], R.vo2(7.5, 15.0))
        self.assertIsNotNone(out["a1_below_075"])
        # the simulated runner who pulls the strap off, or slows down himself
        c, sent, tr = sim_coach.ramp_walk(strap_off_at=900)
        self.assertEqual([x[1:] for x in sent[-2:]], [("speed", 2.0), ("incline", 0.0)])
        c, sent, tr = sim_coach.ramp_walk(lower_at=900)
        self.assertEqual([x[1:] for x in sent if x[0] >= 900], [("incline", 0.0)])


class Choosing(unittest.TestCase):
    def test_never_a_weekday_default(self):
        for day in DAYS:
            self.assertNotEqual(C.default_kind(day), "ramp")
            self.assertNotEqual(C.planned_kind(day), "ramp")
            self.assertNotEqual(C.planned_kind(day, None, {}), "ramp")

    def test_not_from_workout_today(self):
        for day in DAYS:
            self.assertEqual(C.planned_kind(day, None, {"workout_today": "ramp"}), C.default_kind(day))
            self.assertEqual(C.planned_kind(day, None, {"workout_today": "Max test"}), C.default_kind(day))
            self.assertEqual(C.planned_kind(day, None, {"workout_today": "hiit"}), "hiit")   # as before

    def test_the_tray_choice_is_the_only_way(self):
        for day in DAYS:
            self.assertEqual(C.planned_kind(day, "ramp"), "ramp")
            self.assertEqual(C.planned_kind(day, "ramp", {"workout_today": "hiit"}), "ramp")
        self.assertEqual(C.NAMES["ramp"], "Max test")

    def test_tray_click_cycles_jog_hiit_max_test(self):
        self.assertEqual([C.cycle(k) for k in ("jog", "hiit", "ramp")], ["hiit", "ramp", "jog"])

    def test_ready_screen_says_max_test(self):
        self.assertTrue(C.switch_hint("ramp").endswith("0 Max test · 3 Jog · 6 HIIT"))
        self.assertTrue(C.switch_hint("jog").endswith("0 Jog · 3 HIIT · 6 Max test"))

    def test_planned_max_test_runs_if_the_incline_is_left_alone(self):
        ch = C.Chooser("ramp", 0.0, 0.0)
        for t in range(13):
            ch.feed(float(t), 0.0)
        self.assertFalse(ch.is_open(12.0))
        self.assertEqual(ch.kind, "ramp")

    def test_reachable_from_the_treadmill_and_never_lost(self):
        """All three from the treadmill, and a wrong turn can always be undone."""
        for first in ("jog", "hiit"):
            ch = C.Chooser(first, 0.0, 0.0)
            ch.feed(1.0, 6.0)
            self.assertEqual(ch.kind, "ramp")
            ch.feed(2.0, 0.0)
            self.assertEqual(ch.kind, first)
            ch.feed(3.0, 6.0)
            self.assertEqual(ch.kind, "ramp")
        ch = C.Chooser("ramp", 0.0, 0.0)
        ch.feed(1.0, 3.0)
        self.assertEqual(ch.kind, "jog")
        ch.feed(2.0, 0.0)
        self.assertEqual(ch.kind, "ramp")

    def test_a_small_bump_of_the_wheel_cannot_start_or_cancel_it(self):
        for first in ("jog", "hiit", "ramp"):
            ch = C.Chooser(first, 0.0, 0.0)
            for t, inc in enumerate((0.5, 1.0, 0.5, 0.0, 1.0)):
                ch.feed(float(t), inc)
                self.assertEqual(ch.kind, first)


class FromTheTreadmill(unittest.TestCase):
    """The whole path the runner takes on the belt: START, the incline picks the workout, the window closes,
    the coach starts with that incline still on the console and a belt that takes time to speed up."""

    def go(self, planned, wheel, secs=700, coach_for=None):
        """wheel: {second after START: incline the runner sets}. -> (kind, coach, sent, console incline)."""
        ch = C.Chooser(planned, 0.0, 0.0)
        t, mph, inc, tgt = 0.0, 0.5, 0.0, 0.5
        while ch.is_open(t):
            inc = wheel.get(int(t), inc)
            ch.feed(t, inc)
            t += 1
        kind = ch.kind
        if kind == "ramp":
            c = RampCoach(CFG, t)
        elif kind == "hiit":
            from hiit import HiitCoach
            c = HiitCoach(CFG, t, state={"sessions": 3})
        else:
            from coach import EasyCoach
            c = EasyCoach(CFG, t)
        sent, t0 = [], t
        while t < t0 + secs:
            mph += max(-1 / 3.5, min(1 / 3.5, tgt - mph))     # the belt takes 3.5 s per mph
            kw = {"hr5": 140} if kind == "ramp" else {}
            for a in c.tick(t, round(mph, 2), inc, True, 140, None, False, 0.5, **kw):
                if a[0] == "speed":
                    tgt = a[1]; sent.append((round(t - t0), *a))
                elif a[0] == "incline":
                    inc = a[1]; sent.append((round(t - t0), *a))   # the console shows the new incline at once
            t += 1
        return kind, c, sent, inc

    def test_max_test_planned_and_nothing_touched(self):
        kind, c, sent, inc = self.go("ramp", {})
        self.assertEqual(kind, "ramp")
        self.assertEqual(c.phase, "ramp")
        self.assertIsNone(c.stop_reason)
        self.assertEqual([x[1:] for x in sent][2:], [("speed", 4.0), ("speed", 6.0), ("incline", 1.0), ("incline", 2.0),
                                                 ("incline", 3.0), ("incline", 4.0)])
        self.assertEqual([x[0] for x in sent][3:], [450, 480, 540, 600, 660])

    def test_max_test_picked_with_the_incline_at_6_from_a_jog_day(self):
        kind, c, sent, inc = self.go("jog", {2: 2.5, 3: 4.0, 4: 6.0})
        self.assertEqual(kind, "ramp")
        self.assertIsNone(c.stop_reason)                         # the 6 % left on the console is not a takeover
        self.assertEqual(c.phase, "ramp")
        self.assertEqual([x[1:] for x in sent][:4], [("incline", 0.0), ("speed", 4.0), ("speed", 6.0), ("incline", 1.0)])
        self.assertEqual(inc, 4.0)                               # 4th ramp minute by 700 s

    def test_overshooting_the_wheel_still_gives_the_max_test(self):
        kind, c, sent, inc = self.go("jog", {2: 5.0, 3: 9.0, 4: 12.0}, secs=60)
        self.assertEqual(kind, "ramp")
        self.assertIsNone(c.stop_reason)
        self.assertEqual([x[1:] for x in sent], [("incline", 0.0), ("speed", 4.0)])

    def test_jog_and_hiit_picked_by_level_start_clean(self):
        for planned, wheel, want in (("jog", {}, "jog"), ("jog", {2: 3.0}, "hiit"), ("ramp", {2: 3.0}, "jog"),
                                     ("ramp", {2: 6.0}, "hiit"), ("jog", {2: 6.0, 6: 3.0}, "hiit"),
                                     ("jog", {2: 6.0, 6: 0.0}, "jog")):
            kind, c, sent, inc = self.go(planned, wheel, secs=60)
            self.assertEqual(kind, want, (planned, wheel))
            self.assertEqual(c.mode, "auto", (planned, wheel))   # the coach is driving, not taken over
            self.assertEqual(inc, 0.0, (planned, wheel))         # warm-up put the incline back to 0
            self.assertNotEqual(getattr(c, "phase", None), "ended")

    def test_stop_during_the_max_test_sends_nothing_more(self):
        kind, c, sent, inc = self.go("ramp", {}, secs=600)
        n = len(sent)
        t = 700.0
        for _ in range(5):                                       # STOP: the treadmill says paused, the belt slows to 0
            self.assertEqual(c.tick(t, 3.0, inc, False, 150, None, False, 0.5, hr5=150), [])
            t += 1
        for _ in range(600):                                     # even if the belt runs again: hands off for good
            self.assertEqual(c.tick(t, 1.0, inc, True, 150, None, False, 0.5, hr5=150), [])
            t += 1
        self.assertEqual((c.phase, c.mode, c.stop_reason), ("ended", "done", "Belt stopped"))


if __name__ == "__main__":
    unittest.main()
