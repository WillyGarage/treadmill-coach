"""Easy-day coaching: the treadmill sets its own speed from the heart strap. Pure logic, no
Bluetooth, no tkinter: a listener feeds it readings once a second and carries out what it
returns; test_coach.py drives it with made-up readings. Every number comes from the "easy_day"
section of the settings file (coaching.json, see coaching.example.json).

Always on: it starts with the belt, nothing to arm. It never starts or stops the belt. No speed
cap of its own (capture_all.MAX_MPH stays as a bug guard).

Phases, on belt-moving time (pauses don't count):
  warm-up  belt to warmup_mph at once (3-s countdown). Ends when the 15-s heart rate reaches
           threshold - warmup_end_below (after at least 60 s), or at warmup_max_s.
  steady   speed follows the heart (below), incline as it is.
           (The plan is warm-up + steady_s flat + climb_s at the climb incline; the warm-up is extra time.)
  climb    after steady_s of steady: one countdown, then incline to climb_incline and speed down to
           climb_mph (never up), then speed follows the heart again.
  flat     after climb_s of climb: one countdown, incline back to 0, and the coach keeps steering
           at the same alpha1 until the runner presses STOP. No end.

Two loops: alpha1 sets the target heart rate; a fast PI on heart rate drives the speed. Aim:
alpha1 a1_target (0.85, one number).
  Outer loop, every alpha1 window (strap.live_view closes one every 5 s, each over the last 2
  minutes): implied target = the window's own mean heart rate + (alpha1 - 0.85) / a1_slope
  (alpha1 per bpm, a rough rule of thumb; it differs between people), smoothed into the target by
  an exponential average over a1_tau_s. Using the heart rate the window measured, not the current
  one, keeps the target from running ahead of alpha1's 2-minute lag. Every window counts if its
  artifacts are under 5% and its beats are all after the belt started. A rising heart at higher
  rates reads alpha1 high, which can feed itself (reads "easy" -> target up -> faster -> heart
  rises -> reads "easy"), so that bias is taken off each window first, and a window whose heart
  rate moved a lot gets a smaller say in the average: see A1_RISE_BETA and A1_TREND_T0. The
  screen shows the raw window and its smoothed value.
  Inner loop, every pi_every_s (5 s): incremental PI on 15-s heart rate vs the target,
  speed -= kp x change in error + ki x error x 5 s. One command moves at most max_step_mph
  (0.5 mph, so no countdown mid-run). No other limits.
  Nudging the target by a fixed multiple of (alpha1 - aim) per window instead was tried and ran
  ahead of alpha1, so the target is matched to the heart rate each window measured.
The first target is the one the last workout ended on (threshold_start_bpm - 5 the first time).
Internally self.thr = target + 5.

Signal trust: the heart reading is untrusted when it is missing, when a beat was lost within
the last trust_lost_s (15: the coach steers on a 15-s heart rate, which a lost beat contaminates), when it
jumps more than trust_jump_bpm in 15 s with no matching speed change, when it sits at half or double the
recent trusted heart rate, or when the 5-s and 15-s rates disagree by over trust_rate_gap_bpm. Trust comes
back after trust_clean_s (20) with none of those. While untrusted the coach freezes: no heart-driven change
to speed or incline, up or down (the speed is held, the PI does not accumulate), and when trust returns the
PI restarts from the current belt speed. Changes from the workout's clock still happen on time when they
lower the speed (end of an interval, cool-down, a step down); clock-driven raises wait for trust. The only
limits on a trusted signal are the PI's max_step_mph and the bug guard (CMD_MAX_MPH).

Safety: 3-s countdown before any change over 0.5 mph and before every incline change; a
console speed/incline press = manual until the next phase; strap silent = hold, however long
(no slow-down to a walk). Pausing the belt: hold; on resume (the belt restarts at 0.5 mph)
the coach counts down and puts the speed and incline back. Console STOP and the safety clip
are never touched. Modes: auto (we send), guidance (control refused: the screen shows the target,
the runner presses the keys), manual (the runner took over), done.
"""
import math

KMH = 1.609344
# Each rule/constant below carries a goal tag: G1 never off the belt, G2 alpha1 drives tightly and
# smoothly, G3 the target follows alpha1, G4 proven before anyone runs on it, G5 a plain screen. ratchet.py holds them.
GRACE_S = 4.0          # [G1] after our command, how long the console may take to show it...
RAMP_S_PER_MPH, RAMP_S_PER_PCT = 3.5, 4.0   # ...plus the belt's ramp (about 3 s per mph; incline is slower)
SPEED_TOL, INC_TOL = 0.05, 0.25  # [G1] mph / % away from what we expect = a console key was pressed (keys step 0.1 / 0.5; test_coach.Takeover)
LEVEL_NUDGE_PCT = 0.5  # [G1] workout start, console already says 0%: 0.5 then 0, so the deck levels
COUNTDOWN_S = 3        # [G1] warning before any change over 0.5 mph and every incline change (test_coach.Climb)
GRAPH_S, GRAPH_STEP_S = 600, 5   # [G5] the screen's graph: last 10 minutes, a point every 5 s
# Every alpha1 window counts: gating windows on a steady heart rate threw away most of the readings.
# Two corrections keep that safe:
#  - bias: a RISING heart at higher rates still reads alpha1 high: A1_RISE_BETA alpha1 per bpm/min of
#    rise, capped at A1_RISE_CAP bpm/min, phased in between the two heart rates of A1_RISE_HR. Below
#    that range and for a falling heart no correction is made. It points the safe way: it is what
#    stops the reads-easy / target-up / faster feedback loop.
#  - noise: a reading's scatter grows with the heart rate's trend. Weight in the average =
#    1 / (1 + (trend / A1_TREND_T0)^2): half at A1_TREND_T0, less beyond. Never zero, no cut-off.
#    test_coach.ClosedLoop checks that a rise bias three times the corrected one still stays under the limit.
# trend = strap_stress.dfa_at "trend" (signed least-squares slope inside the window, bpm per minute).
# Without it (old callers, simulations) it is estimated from "drift" (max - min of four 30-s averages,
# whose centres are 90 s apart): |trend| ~ drift / 1.5, sign unknown so no bias correction.
# The numbers below are round, made-up starting points: measure your own before relying on them.
A1_RISE_BETA = 0.03        # alpha1 per bpm/min of rise ...
A1_RISE_CAP = 4.0          # ... counted up to this many bpm/min ...
A1_RISE_HR = (130.0, 140.0)  # ... none below the first heart rate, all of it from the second
A1_EARLY_ADJ = 0.0          # [G2] alpha1 added in belt minutes 3-12 (off: a per-person offset is not a safe default)
# Other options left off: easy_day pi_hr_tau_s (filtering the heart the PI sees: cuts reversals but costs time near
# the target) and pi_err_deadband_bpm (same trade). pi_reverse_deadband_mph is the one that cuts reversals within
# the tolerance on heart and alpha1.
A1_TREND_T0 = 5.0          # bpm/min at which a reading counts half
A1_EARLY_WEIGHT = 0.5      # [G3] say of a window closing in belt minutes A1_EARLY_SPAN (1.0 = like any other)
A1_EARLY_SPAN = (3.0, 15.0)
# With the early feed-forward (easy_day early_ff_bpm, EasyCoach._ff): early in a workout the heart rate where
# alpha1 reads 0.85 can sit well under the day's level, so readings from that stretch have A1_EARLY_WEIGHT of the
# say in the day's level until it is over.
# A command with no reply or refused: the coach watches the belt LINK_VERIFY_S (+ the belt's ramp time) for
# the command having worked anyway (a missed reply); if not, it retries on the next tick, then every LINK_RETRY_S,
# the whole workout. Evidence: test_coach.Link; the scorecard suite's dropped-reply fault (scorecard_suite.py).
# After an incline change (flat -> climb, climb -> flat) the coach goes straight to the speed it predicts
# (climb_ratio x the flat speed, or back up by the same ratio) and can hold it FF_HOLD_S, so the heart-rate PI
# doesn't chase the heart's transient. Only a heart more than FF_ESCAPE_BPM off target lets the PI in early.
# Goal 2 (not jerky). Evidence: test_coach.Transition on sim_coach.ClimbBody: the predicted speed is what matters;
# holding it does not help and hurts when the prediction is off. So the hold is 0 and the ratio is learned from
# every workout (_settled_ratio).
FF_HOLD_S = 0.0     # off (see above)
FF_ESCAPE_BPM = 8.0     # [G2] only used when FF_HOLD_S > 0
# Climb/flat ratio learning: a made-up example of the heart's response in bpm per mph flat and at 15% (flat
# 15 bpm per mph, climb RATIO_GAIN_15) and a slow upward drift at a steady effort. Used by _settled_ratio.
RATIO_GAIN_15 = 20.0      # bpm per mph at 15%
RATIO_DRIFT = 0.5         # bpm per minute at a steady effort
RATIO_MAX_ADJ_BPM = 20    # hearts further apart than this (after drift): don't learn
CLIMB_SETTLE_S = 240      # the climb's first 4 minutes are the switch's transient
LINK_VERIFY_S = 4.0     # [G1] the belt answers a command within ~3 s plus its ramp
LINK_RETRY_S = (20.0, 30.0)   # after the 2nd failure in a row, then after every further one
BANNER_S = 8           # [G5] how long "Slowing to 4.2: ..." stays up after a change
CLAUDE_BANNER_S = 20   # [G5] a live command from an outside operator stays up longer
CMD_MAX_MPH = 8.0      # [G1] bug guard only, not a coaching limit; same as capture_all.MAX_MPH: a command can never ask for more
_UNSET = object()      # tick(lost_s=...) not given at all: an old caller (simulations), no signal-trust checks

# [G2] defaults; the live numbers come from the settings file's "easy_day" section. All values here are
# round, made-up examples (see coaching.example.json): tune them for the person on the belt.
DEFAULTS = {"warmup_mph": 4.0, "warmup_max_s": 300, "warmup_end_below": 10, "warmup_min_s": 60,
            "steady_s": 900, "climb_incline": 15, "climb_mph": 3.0, "climb_s": 900,
            "threshold_start_bpm": 120, "aim_below": [8, 2], "min_gap_s": 40,
            "a1_target": 0.85, "a1_slope": 0.02, "a1_tau_s": 300, "pi_reverse_deadband_mph": 0.3, "pi_reverse_window_s": 120, "pi_every_s": 5, "kp": 0.12, "ki": 0.005, "max_step_mph": 0.5,
            # [G2] climb speed = this x the flat speed until a workout teaches it
            "climb_speed_ratio": 0.75,
            "switch_base_s": 120,   # [G2] incline switch speed from this many seconds' average
            "ratio_settle_s": 180, "ratio_hr_match_bpm": 5,   # [G2] settled stretch for _settled_ratio (hr_match: unused)
            # Signal trust: a strap that reads every other beat must never speed the belt up.
            "trust_lost_s": 15, "trust_jump_bpm": 12, "trust_clean_s": 20, "trust_half_pct": 12,
            "trust_rate_gap_bpm": 20}


def queued_tests(st, today):
    """coach-state.json's queued one-shot tests (steps_next_jog, test_next_jog) -> (steps_ok, test, note).
    They only run when tests_ok_on equals today's date (YYYY-MM-DD); otherwise they stay queued and note
    says so, so a queued test never runs on a day the runner expects a normal workout. note is None when
    nothing is queued or all of it runs."""
    queued = bool(st.get("steps_next_jog") or st.get("test_next_jog"))
    ok = st.get("tests_ok_on") == today
    if queued and not ok:
        return False, None, (f"queued test NOT run this jog (steps_next_jog={st.get('steps_next_jog')}, "
                             f"test_next_jog={st.get('test_next_jog')}): tests_ok_on is {st.get('tests_ok_on')}, "
                             f"not {today}; they stay queued")
    return bool(st.get("steps_next_jog")), st.get("test_next_jog"), None


def r1(x):
    return round(x + 1e-9, 1)


def mmss(s):
    s = max(0, int(s))
    return f"{s // 60}:{s % 60:02d}"


def a1_corrected(a1, a1_hr, trend):
    """alpha1 with the rising-heart bias taken off (see A1_RISE_BETA)."""
    if a1 is None or trend is None or a1_hr is None or trend <= 0:
        return a1
    lo, hi = A1_RISE_HR
    phase_in = max(0.0, min(1.0, (a1_hr - lo) / (hi - lo)))
    return a1 - A1_RISE_BETA * min(trend, A1_RISE_CAP) * phase_in


def a1_weight(trend, drift=None):
    """A window's say in the 90-s average, 0-1: smaller the more its heart rate moved (A1_TREND_T0)."""
    if trend is None:
        trend = drift / 1.5 if drift is not None else A1_TREND_T0   # unknown movement: half a say
    return 1.0 / (1.0 + (abs(trend) / A1_TREND_T0) ** 2)


def start_threshold(end_targets):
    """coach-state.json threshold_bpm for the next workout (target + 5) from the end targets of the last
    workouts: their median over the last 3. One odd workout moves a "use the previous end" start a lot;
    the median shrugs it off."""
    import statistics
    ends = [e for e in (end_targets or []) if e][-3:]
    if not ends:
        return None
    return round(statistics.median(ends) + 5, 1)


def next_climb_ratio(learned):
    """coach-state.json climb_ratio for the next workout: the mean of the last 3 learned climb/flat ratios.
    One workout's estimate scatters, so taking the last one alone can start the climb too fast or too slow;
    the mean is about not following one workout's noise."""
    rs = [r for r in (learned or []) if r][-3:]
    return round(sum(rs) / len(rs), 3) if rs else None


class EasyCoach:
    def __init__(self, cfg, now, threshold=None, guidance=False, climb_mph=None, flip_down_hr=None,
                 climb_ratio=None, steps=None, steps_label=None, climb_hold_s=0):
        self.cfg = cfg
        # One-shot tests (coach-state.json "test_next_jog"): the steady hold is a
        # single fixed-speed step after warm-up (steps_label "Steady hold"); the incline step holds
        # the climb's first speed for climb_hold_s with no steering, to measure the climb's effect.
        self.steps_label = steps_label or "Speed steps"
        self.climb_hold_s = float(climb_hold_s or 0)
        self.climb_at_s = None        # belt_s when the climb started
        self.climb_test_done = False
        # Speed steps: right after warm-up, fixed speeds for set times with no steering, so the
        # heart and alpha1 response to known speeds can be measured cleanly.
        # [(seconds, mph), ...]; part of the 15-min steady part, so the climb comes at the usual time.
        self.steps = [(float(a), float(b)) for a, b in (steps or [])]
        self.steps_at = None
        self.step_i = -1
        self.steps_done = False
        self.steps_cancelled = False  # an outside "steps off" command (steps_next_jog then stays for the next workout)
        self.p = {**DEFAULTS, **cfg.get("easy_day", {})}
        self.a1_aet = cfg.get("a1_aet", 0.75)
        self.floor_mph = cfg.get("easy_min_mph", 1.0)
        self.every = cfg.get("eval_every_s", 20)
        # flip_down_hr: accepted and ignored (see _threshold: no flip jumps)
        self.thr = float(threshold or self.p["threshold_start_bpm"])
        self.thr_start = self.thr
        self.climb_ratio = float(climb_ratio or self.p["climb_speed_ratio"])   # climb speed / flat speed
        self.learned_ratio = None     # this workout's settled climb/flat speed ratio (saved for next time)
        self.flips = []               # always empty (no flip jumps); kept for callers that read it
        self.flip_logged = 0
        self.part_log = []            # (belt_s, phase, belt mph, heart) once a second, for the climb ratio
        self.climb_start_mph = climb_mph or self.p["climb_mph"]   # last climb's in-band speed, or 3.0
        self.climb_good_mph = None    # this climb's speed when alpha1 last read in band (saved for next time)
        self.mode = "guidance" if guidance else "auto"
        # link to the treadmill: failures are transient; see failed() and _link()
        self.link_retry = not guidance   # built in guidance (control refused from the start): screen only
        self.verify = None            # (kind, value, until): watching the belt after a missed reply
        self.retry_at = None          # when to try sending again while in guidance
        self.fail_n = 0               # failures in a row
        self.cmd_failed = 0           # this workout: commands that failed (no reply or refused)
        self.cmd_late_ok = 0          # ... of which the belt did anyway (reply missed)
        self.cmd_retries = 0          # times the coach went back to sending after a failure
        self.guidance_s = 0.0         # belt seconds spent in guidance
        self.last_sent = []           # the newest commands handed to the listener
        self.link_log = []            # lines for the listener to log (it clears them)
        self.ff_until = -1e9          # feed-forward hold after an incline change (FF_HOLD_S)
        self.phase = "warmup"
        self.belt_s = 0.0             # belt-moving seconds: the plan's clock
        self.warm_end_s = None        # when warm-up actually ended
        self.steady_s = 0.0           # seconds steered after warm-up (threshold only saved after 5 min)
        self.started = False          # warm-up speed requested
        self.target_mph = None
        self.target_inc = None
        self.sent_at = -1e9
        self.grace_until = -1e9      # no console-key detection until the belt has had time to get there
        self.changed_at = -1e9
        self.next_eval = None
        self.pending = None           # {"kind", "value", "due", "text", "from", "then_speed", "glide"}
        self.glide = None             # speed following the deck after an incline switch {"a", "b", "t0", "T"}
        self.dropout_slowed = False
        self.was_moving = False
        self.max_mph = 0.0
        self.auto_s = 0.0
        self.last_t = now
        self.belt = (None, None)
        self.last_reason = ""
        self.banner = None            # (text, until, "down"/"up")
        self.a1_seen = None           # newest alpha1 window time already used for the threshold
        self.a1_med = None            # the newest clean alpha1 window (raw)
        self.a1_smooth = None         # its exponential average over a1_tau_s (what the target follows)
        self.thr_moved = None         # ("up"/"down", when) for the screen's arrow
        self.t_first = now            # first tick: belt start (windows must not reach before it)
        self.hold_until = -1e9        # unused (kept so older saved snapshots still load)
        self.pi_u = None              # inner PI: the speed it is steering (unrounded), last heart error
        self.pi_e = None
        self.last_dir = None          # ("up"/"down", when) of the last speed change, for the screen
        self.last_win_t = None        # newest alpha1 window seen (for the next-reading countdown)
        self.cycle = None             # (start, seconds) of the current countdown, for the screen's bar
        self.changes = 0
        self.readings = 0             # alpha1 readings so far (the listener logs each one)
        self.a1_raw = None            # newest alpha1 window, even before the coach uses them
        self.history = []             # last 10 min for the screen's graph: (belt_s, heart, target, implied)
        self.hist_at = -1e9
        self.pending_implied = []     # implied heart rates from windows since the last history sample
        self.warm_log = []            # (belt_s, mph, hr15, clean) through warm_level's fit second (see _warm_level)
        self.warm_done = False
        self.warm_level = None        # {"level", "point", "shift"} once fitted, for the log
        # live commands from an outside operator (command() below), e.g. relayed from a phone
        self.held = False             # "hold": no heart-rate steering until "resume" (plan steps still happen)
        self.freeze_until = -1e9      # "target": alpha1 doesn't move the target until then
        self.cmd_speed = None         # "speed": a one-off speed the next tick sends (usual countdown rules)
        self.commands = []            # (belt_s, command, arg, ok) for the log
        # signal trust (tick(lost_s=...)); sig_on stays False for callers that never pass lost_s
        self.sig_on = False
        self.untrusted = False        # frozen: no heart-driven change, no clock-driven raise
        self.clean_s = 0.0            # consecutive clean seconds
        self.lost_s = None            # seconds since the strap's last lost beat (as the last tick saw it)
        self.hr_missing = False       # the last tick had no heart reading
        self.trust_ref = []           # (t, hr15) readings taken while trusted: what half/double is measured against
        self.sig_hist = []            # (t, hr15, commanded mph) for the 15-s jump check

    # ---- numbers ---------------------------------------------------------------------------
    def target(self):
        return round(self.thr - 5 - self._ff())

    def _ff(self):
        """The early dip, fed forward (easy_day early_ff_bpm, 0 = off): early in a workout the heart rate where
        alpha1 reads 0.85 can sit under the day's level until belt minute early_ff_full_min and be back by
        early_ff_end_min. The target follows that expected path; alpha1 corrects the day's level (self.thr)
        on top. 0 after early_ff_end_min, so end targets and coach-state are unchanged."""
        e = self.p.get("early_ff_bpm", 0) or 0
        if not e or getattr(self, "kind", "easy") != "easy":
            return 0.0
        full, end = self.p.get("early_ff_full_min", 5.0), self.p.get("early_ff_end_min", 15.0)
        m = self.belt_s / 60
        return e * max(0.0, min(1.0, (end - m) / (end - full)))

    def aim(self):
        """The target +-2 (what the screen draws as green)."""
        t = self.target()
        return t - 2, t + 2

    def warm_end_hr(self):
        return round(self.thr - self._ff() - self.p["warmup_end_below"])

    # ---- what the screen shows ----------------------------------------------------------
    def view(self, now):
        lo, hi = self.aim()
        p = self.p
        warm_end, climb_at, end = self._times()
        v = {"mode": "auto" if self.verify else self.mode, "phase": self.phase, "clock_s": int(self.belt_s),
             "total_s": end if self.phase != "flat" else max(end + 60, int(self.belt_s) + 30),
             "target_mph": self.target_mph, "target_inc": self.target_inc,
             "aim_lo": lo, "aim_hi": hi, "target_hr": self.target(), "threshold": round(self.thr), "threshold_start": round(self.thr_start),
             "a1_aet": self.a1_aet, "warm_end_hr": self.warm_end_hr(),
             "timeline": [("Warm-up", 0, warm_end)] +
                         ([("Steps" if self.steps_label == "Speed steps" else "Hold", warm_end, warm_end + self._steps_total())]
                          if self.steps else []) +
                         [("Steady", warm_end + (self._steps_total() if self.steps else 0), climb_at),
                          (f"Climb {p['climb_incline']:g}%", climb_at, end)] +
                         ([("Flat", end, max(end + 60, self.belt_s + 30))] if self.phase == "flat" else []),
             "reason": self.last_reason, "changes": self.changes,
             "since_change": int(now - self.changed_at) if self.changed_at > 0 else None,
             "next_check_s": self.next_reading_s(now),
             "a1_med": self.a1_med, "a1_smooth": None if self.a1_smooth is None else round(self.a1_smooth, 2),
             "a1_raw": self.a1_raw, "graph": list(self.history),
             "a1_target": self.p["a1_target"], "last_dir": self.last_dir[0] if self.last_dir and now - self.last_dir[1] < 12 else None,
             "a1_lo": self.cfg.get("a1_easy_low", 0.85), "a1_hi": self.cfg.get("a1_easy_high", 1.0),
             "aim_trend": self.thr_moved[0] if self.thr_moved and now - self.thr_moved[1] < 60 else None}
        if self.phase == "warmup":
            v["next"] = f"Ends at heart {self.warm_end_hr()} or in {mmss(p['warmup_max_s'] - self.belt_s)}"
        elif self.phase == "steps":
            into = self.belt_s - (self.steps_at or self.belt_s)
            acc = 0.0
            for i, (secs, mph) in enumerate(self.steps):
                acc += secs
                if into < acc:
                    nxt = (f"{self.steps[i + 1][1]:.1f} mph in {mmss(acc - into)}" if i + 1 < len(self.steps)
                           else f"Steering resumes in {mmss(acc - into)}")
                    v["next"] = (f"Step {i + 1} of {len(self.steps)} · {nxt}" if len(self.steps) > 1
                                 else f"{self.steps_label}: {mph:.1f} mph\n{nxt}")
                    break
            if self.steps_label != "Speed steps":
                v["phase_word"] = self.steps_label.upper()
        elif self.phase == "steady":
            v["next"] = f"Climb {p['climb_incline']:g}% in {mmss(climb_at - self.belt_s)}"
        elif self.phase == "climb" and self.climb_testing():
            v["next"] = f"Incline test: speed fixed\nSteering in {mmss(self.climb_at_s + self.climb_hold_s - self.belt_s)}"
            v["phase_word"] = "CLIMB TEST"
        elif self.phase == "climb":
            v["next"] = f"Flat again in {mmss(end - self.belt_s)}"
        elif self.phase == "flat":
            v["next"] = "Press STOP when you're done"
        else:
            v["next"] = "Press STOP when you like"
        if self.held:
            v["next"] = "Speed held by Claude\n" + v["next"]
        left = v["next_check_s"]
        if left is not None:   # the draining bar: full when a window closes, empty at the next one
            v["next_check_frac"] = max(0.0, min(1.0, left / 5))
        if self.banner and now < self.banner[1]:
            v["banner"] = {"text": self.banner[0], "dir": self.banner[2]}
        if self.pending:
            v["countdown"] = {"text": self.pending["text"], "n": max(1, int(self.pending["due"] - now + 0.999))}
        return v

    SNAP = ("phase", "belt_s", "warm_end_s", "steady_s", "thr", "thr_start", "target_mph", "target_inc",
            "changes", "mode", "max_mph", "auto_s", "cmd_failed", "cmd_late_ok", "cmd_retries", "guidance_s", "fail_n", "a1_med", "a1_smooth", "climb_start_mph", "climb_good_mph", "pi_u", "pi_e", "history",
            "climb_ratio", "learned_ratio", "hold_until", "ff_until",
            "steps", "steps_at", "step_i", "steps_done", "held", "freeze_until", "commands",
            "steps_label", "climb_hold_s", "climb_at_s", "climb_test_done",
            "untrusted", "clean_s", "trust_ref", "warm_done", "warm_level")

    def snapshot(self, now):
        """Enough to carry this workout's coaching across a listener restart."""
        d = {k: getattr(self, k) for k in self.SNAP}
        d["at"] = now
        # not restored: what this coach is running with, for status displays
        d["settings"] = {k: self.p.get(k) for k in ("a1_target", "a1_slope", "a1_tau_s", "kp", "ki",
                                                    "pi_deadband_mph", "max_step_mph", "climb_speed_ratio",
                                                    "trust_lost_s", "climb_ki_scale", "climb_ki_after_s", "deck_glide_s",
                                                    "a1_switch_s", "a1_switch_weight", "climb_predict")}
        d["settings"]["flip_n"] = 999          # no flip jumps ("flips off")
        d["settings"]["a1_trend_half_bpm_min"] = A1_TREND_T0   # every window counts, weighted
        d["kind"] = getattr(self, "kind", "easy")
        d["target_now"] = self.target()
        return d

    def restore(self, d, now):
        """Pick up a workout another listener was coaching (restart mid-workout). The belt clock
        carries on as if it kept moving; the coach then puts back its speed and incline if the
        belt isn't at them (same as after a pause)."""
        for k in self.SNAP:
            if k in d:
                setattr(self, k, d[k])
        self.belt_s += max(0.0, now - d["at"])
        if self.mode == "manual":
            self.mode = "auto"   # it can't know what was pressed meanwhile; the next phase would retake anyway
        self.history = [tuple(x) for x in self.history]
        self.hist_at = self.history[-1][0] if self.history else -1e9
        self.started, self.was_moving, self.last_t = True, False, now
        self.untrusted, self.clean_s = True, 0.0   # a restart forgets the 15-s history: clean 20 s first
        self.next_eval = now + self.every
        self.last_reason = "Picked up where coaching was"

    def stop(self, why):
        """Hands off for good (the runner stopped coaching, or stopped the belt)."""
        self.mode, self.pending = "done", None
        self.last_reason = why

    # ---- one tick --------------------------------------------------------------------------
    def tick(self, now, belt_mph, belt_inc, moving, hr15, a1, a1_ok, strap_gap, a1_hr=None, a1_t=None,
             a1_drift=None, hr_slope=None, lost_s=_UNSET, hr5=None, a1_trend=None):
        """belt_mph/belt_inc: the treadmill's latest; moving: belt running; hr15: 15-s strap heart
        rate or None; a1/a1_ok: newest alpha1 window and whether it's usable; a1_hr/a1_t: that
        window's mean heart rate and end time; strap_gap: seconds since the last beat (None = no
        strap); lost_s: seconds since the strap's last lost beat (None = none yet; leave it out and the
        signal-trust checks are off, as in the simulations);
        hr5: the 5-s heart rate. -> list of actions ("speed", mph), ("incline", pct), ("beep", n)."""
        out = []
        dt = max(0.0, now - self.last_t)
        self.last_t = now
        if self.mode == "done":
            return out
        self.belt = (belt_mph, belt_inc)
        if not moving:
            self.was_moving = False
            self.pending = None
            if self.glide:
                self.target_mph, self.glide = self.glide["b"], None
            if self.mode == "auto" and self.started:
                self.last_reason = "Belt paused: press GO and the coach puts the speed back"
            return out
        resumed = self.started and not self.was_moving
        self.was_moving = True
        self.belt_s += dt
        if self.mode == "auto":
            self.auto_s += dt
        self._pm_update(now, dt, belt_mph, belt_inc)
        if self.phase in ("steady", "climb", "flat"):
            self.steady_s += dt
        out += self._link(now, dt, belt_mph, belt_inc)
        if a1 is not None:
            self.a1_raw = round(a1, 2)   # newest window, used or not (the screen greys it until used)
        if hr15 is not None:             # the heart rate the speed PI steers on (pi_hr_tau_s)
            ft = self.p.get("pi_hr_tau_s", 0) or 0
            self.pi_hr = hr15 if (ft <= 0 or getattr(self, "pi_hr", None) is None) else self.pi_hr + (hr15 - self.pi_hr) * min(1.0, dt / ft)
        if self.phase in ("steady", "climb") and hr15 is not None and (not self.part_log or self.belt_s - self.part_log[-1][0] >= 1):
            self.part_log.append((self.belt_s, self.phase, belt_mph, hr15))
        self.a1_trend = a1_trend
        self._warm_level(belt_mph, hr15, lost_s)
        self._threshold(now, hr15, a1, a1_ok, a1_t, a1_drift, a1_hr)
        self._remember(hr15)
        self._sig_update(now, dt, hr15, lost_s, hr5)

        # ---- phase changes ----
        if not self.started:
            self.started = True
            self.next_eval = now + self.every
            out += self._start_warmup(now, belt_mph, belt_inc)
            return out
        if resumed:
            out += self._resume(now, belt_mph, belt_inc)
        if self.phase == "warmup":
            hr_ready = hr15 is not None and hr15 >= self.warm_end_hr() and self.belt_s >= self.p["warmup_min_s"]
            if hr_ready or self.belt_s >= self.p["warmup_max_s"]:
                self.phase, self.warm_end_s = ("steps" if self.steps else "steady"), self.belt_s
                self.steps_at = self.belt_s if self.steps else None
                # (No hold after warm-up: alpha1 moves the target from the first reading; a rising
                # heart is corrected and weighted down instead. The scorecard showed the hold cost time near the aim.)
                self._retake(now, belt_mph, belt_inc)
                self.last_reason = (f"Warm-up done: heart {hr15}" if hr_ready else "Warm-up done: 5 minutes") + \
                    ": speed follows your heart now"
                self.next_eval = now   # the heart-rate PI starts at once
                out.append(("beep", 2))
        if self.phase == "steps":
            # (no early return: a countdown for the next step runs in the countdown branch below;
            # steering stays off because the gate further down only steers steady/climb/flat)
            out += self._steps_tick(now, belt_mph, belt_inc)
        _, climb_at, end = self._times()
        if self.phase == "steady" and self.belt_s >= climb_at and not self._frozen():   # (incline never goes up on a poor signal)
            self.phase = "climb"
            self.climb_at_s = self.belt_s
            # The target is not reset to the current heart at the climb: only alpha1 moves it.
            self._retake(now, belt_mph, belt_inc)
            out += self._start_climb(now, belt_mph, belt_inc)
            return out
        if self.phase == "climb" and self.belt_s >= end:
            self.learned_ratio = self._settled_ratio()
            # At the end it inclines down and keeps the same alpha1 until the runner hits stop.
            # No end: the coach steers until STOP.
            self.phase = "flat"
            self._retake(now, belt_mph, belt_inc)
            self.target_inc = 0.0
            self.last_reason = "Plan done: back to flat, alpha1 still steering until you press STOP"
            cur = self.target_mph or belt_mph
            base = self._part_speed("climb") or cur   # the climb's recent average, not the last PI step
            ratio = self.learned_ratio or self.climb_ratio
            flat = r1(base / ratio) if ratio and not self._frozen() else r1(cur)   # same heart, flat: faster
            flat = min(flat, CMD_MAX_MPH)
            out += self._schedule("incline", 0.0, now, "Incline to 0%" + (f"\nSpeed to {flat:.1f} mph" if flat > r1(cur) else ""))
            if flat > r1(cur) and self.pending:
                self.pending["then_speed"] = flat
                self.pending["glide"] = True
                self.target_mph = flat
            self.ff_until = now + COUNTDOWN_S + FF_HOLD_S
            self.changed_at = now
            self.switch_at = now + COUNTDOWN_S
            return out + [("beep", 2)]

        if self.cmd_speed is not None:
            return out + self._command_speed(now)

        # ---- countdown running ----
        if self.pending:
            fm, fi = self.pending["from"]
            if self.mode == "auto" and (fm is not None and abs(belt_mph - fm) > SPEED_TOL or
                                        fi is not None and abs(belt_inc - fi) > INC_TOL):
                self.mode, self.pending = "manual", None   # a console key was pressed during the countdown
                self.last_reason = "You changed it on the console: yours until the next phase"
                return out + [("beep", 1)]
            if now >= self.pending["due"]:
                out += self._due(now, belt_mph)
            return out

        # ---- a console key was pressed ----
        if self.mode == "auto" and now > max(self.grace_until, self.sent_at + GRACE_S):
            if self.target_mph is not None and abs(belt_mph - self.target_mph) > SPEED_TOL or \
               self.target_inc is not None and abs(belt_inc - self.target_inc) > INC_TOL:
                self.mode = "manual"
                self.last_reason = "You changed it on the console: yours until the next phase"
                return out + [("beep", 1)]
        if self.glide:
            return out + self._glide_tick(now, strap_gap is None or strap_gap >= 10 or hr15 is None)
        if self.mode not in ("auto", "guidance") or self.phase not in ("steady", "climb", "flat"):
            return out

        # ---- strap missing ----
        if strap_gap is None or strap_gap >= 10 or hr15 is None:
            # no slow-down to a walk: freeze the speed while the strap is missing beats
            self.last_reason = "No heartbeat: holding speed" if strap_gap is not None else "Strap not on: holding speed"
            return out
        self.dropout_slowed = False
        if self._frozen():
            self.last_reason = self._poor_text()   # no heart-driven change either way; the PI restarts when trusted
            return out
        if self.held:
            self.last_reason = "Claude: holding this speed (steering paused)"
            return out
        if self.climb_testing():
            self.last_reason = "Incline test: speed fixed, no steering"
            self.pi_u = self.pi_e = None   # steering restarts from this speed when the test ends
            self.next_eval = now
            return out
        if self.phase == "climb" and self.climb_hold_s and not self.climb_test_done:
            self.climb_test_done = True    # the test ran: steering from here (the listener clears the flag)

        # ---- inner loop: PI on heart rate vs the alpha1-set target, every 5 s ----
        p = self.p
        if now < self.next_eval:
            return out
        self.next_eval = now + p["pi_every_s"]
        cur = r1(self.target_mph if self.target_mph is not None else belt_mph)
        hr_pi = self.pi_hr if getattr(self, "pi_hr", None) is not None else hr15
        up = (self.target_inc or 0) >= 7.5
        cp = self._pm_cfg() if up else None
        if cp and self.climb_at_s is not None and self.belt_s - self.climb_at_s < cp.get("from_s", 0):
            cp = None
        if cp:
            hr_pi = hr_pi + cp.get("w", 1.0) * self._pm_to_come(cp)   # steer on the heart the speeds sent so far will give
        lead = p.get("climb_lead_s", 0) if up else 0
        if lead and hr15 is not None:   # derivative on the measured heart: steer on where its trend puts it lead s from now
            hr_pi = hr_pi + lead * self._hr_trend(now, hr15, p.get("climb_lead_window_s", 30))
        if bool(cp) != getattr(self, "_pm_on", False):
            self._pm_on = bool(cp)
            self.pi_e = None   # switching between measured and predicted heart: no kick from the jump in error
        e = hr_pi - (self.thr - 5 - self._ff())
        eb = p.get("pi_err_deadband_bpm", 0) or 0
        if eb:
            e = 0.0 if abs(e) <= eb else e - eb * (1 if e > 0 else -1)
        if now < self.ff_until and abs(e) <= FF_ESCAPE_BPM:
            self.pi_u = self.pi_e = None   # the PI starts from this speed when the hold ends
            self.last_reason = f"Settling after the incline change: holding {cur:.1f} for {int(self.ff_until - now)} s"
            return out
        if self.pi_u is None or self.pi_e is None:
            self.pi_u, self.pi_e = cur if self.pi_u is None else self.pi_u, e
        ic = p.get("pi_int_clip_bpm", 0) or 0
        ei = max(-ic, min(ic, e)) if ic else e   # integral on a clipped error: far below target, P does the work
        # on the climb the heart moves more per mph than on the flat, with the same delay, so the same
        # gains can see-saw there (many speed changes a minute, heart swinging around the target)
        g = p.get("climb_pi_scale", 1.0) if up else 1.0
        gi = p.get("climb_ki_scale", g) if up else 1.0
        if cp:
            g, gi = g * cp.get("kp_scale", 1.0), gi * cp.get("ki_scale", 1.0)
        ka = p.get("ki_above_scale", 1.0)   # heart over target: it can fall more slowly than it rises
        if up and gi != 1.0:
            # full strength while the climb is still settling or the heart is far off (a wrong start speed has to be
            # pulled back as fast as before: halved everywhere, "too hard" on the bench went 0.2% -> 2.4%)
            early = self.climb_at_s is not None and self.belt_s - self.climb_at_s < p.get("climb_ki_after_s", 0)
            far = p.get("climb_ki_far_bpm", 0) and abs(e) > p["climb_ki_far_bpm"]
            if early or far:
                gi = 1.0
        self.pi_u = max(self.floor_mph, self.pi_u - g * p["kp"] * (e - self.pi_e)
                        - gi * (ka if e > 0 else 1.0) * p["ki"] * ei * p["pi_every_s"])
        self.pi_e = e
        want = max(cur - p["max_step_mph"], min(cur + p["max_step_mph"], self.pi_u))
        want = min(want, CMD_MAX_MPH)   # the bug guard refuses more, and a refusal ends steering: stay at it instead
        # deadband: a 1-bpm wobble in the 15-s heart rate times kp is ~0.1 mph; without this the belt
        # dithers up and down by 0.1
        db = p.get("pi_deadband_mph", 0.0)
        rdb = p.get("pi_reverse_deadband_mph")
        if up and p.get("climb_deadband_mph") is not None:   # each mph is worth more heart on the hill: finer steps there
            db, rdb = p["climb_deadband_mph"], p.get("climb_reverse_deadband_mph", rdb)
        ld = getattr(self, "last_dir", None)
        if (ld and rdb and now - ld[1] <= p.get("pi_reverse_window_s", 60)
                and (want > cur) != (ld[0] == "up")):
            db = max(db, rdb)   # turning back soon after a change: needs more
        new = r1(want) if abs(want - cur) >= db else cur
        tgt = self.target()
        if new == cur:
            self.last_reason = f"heart {hr15}, target {tgt}: holding"
            return out
        self.last_reason = f"heart {hr15}, target {tgt}: {'faster' if new > cur else 'slower'}"
        self.last_dir = ("up" if new > cur else "down", now)
        return out + self._change(new, now, None)

    # ---- live commands from Claude ---------------------------------------------------------
    def command(self, cmd, arg=None, now=0.0, mins=None, why=None):
        """A command from an outside operator mid-workout (a person or an assistant watching the
        runner remotely; the listener reads a command file and hands it here within a second).
        -> (ok, message). `why` (the operator's reason) goes on the screen's banner after the command.
          target <bpm> [mins]  target heart now; alpha1 doesn't move it for mins (default 5)
          speed <mph>          one-off speed (countdown if more than 0.5 mph); steering carries on
          hold / resume        stop / restart heart-rate steering (the plan's steps, climb, flat still happen)
          aim <alpha1>         the alpha1 the target aims for, from now on
          steps off            end the speed steps now (steering takes over)
          coach off            same as the tray's stop: the belt keeps its speed, the coach lets go
        Never starts or stops the belt; speeds above CMD_MAX_MPH are refused."""
        cmd = (cmd or "").strip().lower()
        arg = None if arg is None else str(arg).strip().lower()
        self._why = " ".join(str(why).split())[:60] if why else None
        if self.mode == "done":
            return self._cmd_log(cmd, arg, False, "coaching is already over for this workout")
        try:
            if cmd == "target":
                bpm = float(arg)
                if not 80 <= bpm <= 190:
                    return self._cmd_log(cmd, arg, False, f"target {bpm:g} is outside 80-190")
                m = float(mins) if mins not in (None, "") else 5.0
                old = self.target()
                self.thr = bpm + 5 + self._ff()
                self.freeze_until = now + m * 60
                if self.target() != old:
                    self.thr_moved = ("up" if self.target() > old else "down", now)
                return self._cmd_log(cmd, arg, True, f"target heart {self.target()}; alpha1 takes over again in {m:g} min",
                                     f"Claude: target {self.target()}", now)
            if cmd == "speed":
                mph = round(float(arg), 1)
                if not 0.5 <= mph <= CMD_MAX_MPH:
                    return self._cmd_log(cmd, arg, False, f"speed {mph:g} is outside 0.5-{CMD_MAX_MPH:g} mph")
                if not self.was_moving:
                    return self._cmd_log(cmd, arg, False, "the belt isn't moving (the coach never starts it)")
                if self.mode == "guidance":
                    return self._cmd_log(cmd, arg, False, "the coach can't send speeds right now (guidance mode)")
                self.cmd_speed = mph
                return self._cmd_log(cmd, arg, True, f"speed to {mph:.1f} mph" + ("" if self.held else "; steering carries on from there"),
                                     f"Claude: speed {mph:.1f}", now)
            if cmd == "hold":
                self.held = True
                return self._cmd_log(cmd, arg, True, "steering paused: the speed stays until resume", "Claude: holding speed", now)
            if cmd == "resume":
                was = self.held
                self.held = False
                self.freeze_until = -1e9
                self.pi_u = self.pi_e = None
                self.next_eval = now
                if self.mode == "manual":
                    self.mode = "auto"
                return self._cmd_log(cmd, arg, True, "steering again" if was else "steering (it wasn't paused)",
                                     "Claude: steering again", now)
            if cmd == "aim":
                a = float(arg)
                if not 0.5 <= a <= 1.3:
                    return self._cmd_log(cmd, arg, False, f"alpha1 aim {a:g} is outside 0.5-1.3")
                self.p = {**self.p, "a1_target": a}
                return self._cmd_log(cmd, arg, True, f"alpha1 aim {a:g} from now on", f"Claude: alpha1 aim {a:g}", now)
            if cmd == "steps" and arg == "off":
                if self.phase == "steps":
                    into = self.belt_s - self.steps_at
                    k = max(0, self.step_i)
                    self.steps = [(into, self.steps[k][1])]   # the timeline shows what actually ran
                    self.steps_cancelled = True
                    self.phase = "steady"
                    self._retake(now, *(self.belt if self.belt[0] is not None else (self.target_mph or 0, 0)))
                    self.next_eval = now
                    self.last_reason = "Claude: speed steps off, speed follows your heart now"
                    return self._cmd_log(cmd, arg, True, "speed steps ended; steering now", "Claude: steps off", now)
                if self.steps and not self.steps_done and self.steps_at is None:
                    self.steps = []
                    self.steps_cancelled = True
                    return self._cmd_log(cmd, arg, True, "no speed steps this workout", "Claude: no speed steps", now)
                return self._cmd_log(cmd, arg, False, "no speed steps running")
            if cmd == "coach" and arg == "off":
                self.stop("Claude stopped coaching: the belt keeps its speed")
                return self._cmd_log(cmd, arg, True, "coaching off; the belt keeps its speed", "Claude: coaching off", now)
        except (TypeError, ValueError):
            return self._cmd_log(cmd, arg, False, f"couldn't read '{arg}'")
        return self._cmd_log(cmd, arg, False, f"unknown command '{cmd} {arg or ''}'".strip())

    def _cmd_log(self, cmd, arg, ok, msg, banner=None, now=0.0):
        why = getattr(self, "_why", None)
        self.commands.append((round(self.belt_s), cmd, arg, ok, why))
        if ok and banner:
            text = banner + (f" · {why}" if why else "")
            self.banner = (text, now + CLAUDE_BANNER_S, "claude")
            self.last_reason = text
        return ok, msg

    def _command_speed(self, now):
        """Send Claude's one-off speed (from tick, so it goes out like every other change)."""
        mph, self.cmd_speed = self.cmd_speed, None
        if self.mode not in ("auto", "manual"):
            return []
        self.mode = "auto"            # the operator asked for it: the coach has the belt again
        self.pending = None
        self.pi_u, self.pi_e = mph, None   # steering (if not held) carries on from this speed
        self.next_eval = now + self.p["pi_every_s"]
        self.last_reason = f"Claude: speed {mph:.1f}"
        return self._change(mph, now, None, f"Claude: speed to {mph:.1f} mph")

    def climb_testing(self):
        return (self.phase == "climb" and self.climb_hold_s > 0 and self.climb_at_s is not None
                and self.belt_s - self.climb_at_s < self.climb_hold_s)

    def failed(self, why, now=None, act=None):
        """A command got no reply or was refused (the listener calls this). Transient: guidance only while it
        lasts. First the coach watches the belt for the command having worked anyway (a missed reply: the
        belt can do it regardless); if it didn't, it retries on the next tick, then every 20-30 s for
        the whole workout. Never starts or stops the belt: retries are the same Set Speed / Set Incline."""
        now = self.last_t if now is None else now
        self.cmd_failed += 1
        self.fail_n += 1
        self.pending = None
        if self.mode == "done":
            return
        self.mode = "guidance"
        act = act or (self.last_sent[-1] if self.last_sent else None)
        bm, bi = self.belt
        if act and act[0] in ("speed", "incline"):
            ramp = abs(act[1] - (bm or 0)) * RAMP_S_PER_MPH if act[0] == "speed" else abs(act[1] - (bi or 0)) * RAMP_S_PER_PCT
            self.verify = (act[0], act[1], now + LINK_VERIFY_S + ramp)
        else:
            self.verify = None
        if self.link_retry:
            self.retry_at = now if self.fail_n <= 1 else now + LINK_RETRY_S[0 if self.fail_n == 2 else 1]
        self.last_reason = f"Treadmill didn't answer ({why}): checking, then trying again"
        self.link_log.append(f"command failed ({why}); {self.fail_n} in a row, {self.cmd_failed} this workout")

    def sent_ok(self):
        """The listener: a command went through. Ends a run of failures."""
        if self.fail_n:
            self.link_log.append(f"treadmill answering again after {self.fail_n} failure(s)")
        self.fail_n = 0

    def _link(self, now, dt, belt_mph, belt_inc):
        """Once a moving tick, in guidance after a failure: did the command work anyway, or is it time to
        retry? -> actions (a retry puts back the coach's speed and incline, with a countdown when big)."""
        if self.mode != "guidance":
            return []
        self.guidance_s += dt
        if self.verify:
            kind, value, until = self.verify
            got = belt_mph if kind == "speed" else belt_inc
            if got is not None and abs(got - value) <= (SPEED_TOL if kind == "speed" else INC_TOL):
                self.verify, self.mode, self.fail_n = None, "auto", 0
                self.cmd_late_ok += 1
                self.sent_at = now
                self.grace_until = max(self.grace_until, now + GRACE_S)
                self.last_reason = "Treadmill was slow to answer, but did it: still steering"
                self.link_log.append(f"{kind} {value:g} reached without a reply: carrying on")
                return []
            if now < until:
                return []
            self.verify = None
        if not self.link_retry or self.retry_at is None or now < self.retry_at:
            return []
        self.mode, self.retry_at = "auto", None
        self.cmd_retries += 1
        self.pi_u = self.pi_e = None   # steering restarts from where the belt is
        self.next_eval = now + self.p["pi_every_s"]
        self.link_log.append(f"retrying (try {self.cmd_retries}): speed {self.target_mph}, incline {self.target_inc}")
        if self.target_mph is None:
            return []
        out = self._resume(now, belt_mph, belt_inc)   # same as after a pause: countdown when big, incline first
        self.sent_at = now
        self.grace_until = max(self.grace_until, now + GRACE_S + COUNTDOWN_S
                               + abs((self.target_mph or 0) - (belt_mph or 0)) * RAMP_S_PER_MPH
                               + abs((self.target_inc or 0) - (belt_inc or 0)) * RAMP_S_PER_PCT)
        if not out and not self.pending:
            self.fail_n = 0              # belt already where the coach wants it: nothing to prove
        self.last_reason = "Trying the treadmill again"
        return out

    # ---- helpers -------------------------------------------------------------------------
    def _steps_total(self):
        return sum(a for a, b in self.steps)

    def _steps_tick(self, now, belt_mph, belt_inc):
        """Speed steps: hold each fixed speed for its time, then hand over to normal steering."""
        into = self.belt_s - self.steps_at
        k, acc = None, 0.0
        for i, (secs, mph) in enumerate(self.steps):
            if into < acc + secs:
                k = i
                break
            acc += secs
        if k is None:                                  # all steps done: normal steering from here
            self.steps_done = True
            self.phase = "steady"
            self._retake(now, belt_mph, belt_inc)
            self.pi_u = self.pi_e = None
            self.next_eval = now
            self.last_reason = "Speed steps done: speed follows your heart now"
            return [("beep", 2)]
        if k != self.step_i:
            mph = r1(self.steps[k][1])
            what = f"Speed step {k + 1} of {len(self.steps)}" if len(self.steps) > 1 else self.steps_label
            if self._frozen() and mph > (self.target_mph or 0.0) + 1e-9:
                self.last_reason = self._poor_text()   # postponed: asked again next second, until its time is over
                return []
            self.step_i = k
            if self.mode == "manual":
                self.mode = "auto"
            self.last_reason = f"{what}: {mph:.1f} mph"
            return [("beep", 1)] + self._change(mph, now, None, f"{what}\n{mph:.1f} mph")
        return []

    def _times(self):
        """(warm-up end, climb start, done) in belt seconds; before warm-up ends, assume it runs full."""
        w = self.warm_end_s if self.warm_end_s is not None else max(self.p["warmup_max_s"], self.belt_s)
        return w, w + self.p["steady_s"], w + self.p["steady_s"] + self.p["climb_s"]

    def _warm_level(self, belt_mph, hr15, lost_s):
        """The day's level from the first minutes (easy_day warm_level). The strap's heart rate over belt
        seconds 60-`s_at` is fitted with a simple heart model (steady heart = offset + b0 x mph + drift x
        minutes, reached through a tau_up / tau_down lag); the fitted day offset predicts where alpha1
        reads 0.85 that day: point = a + b x offset, with a, b, b0 and the lags taken from the settings file
        (see coaching.example.json; they are per-person numbers). At s_at the day's level moves by
        (point + 5 - the start level); alpha1 readings already taken stay on top and keep correcting it.
        Skipped (start rule kept) with under 45 clean seconds or a fit at the edge of its range."""
        w = self.p.get("warm_level")
        if not w or self.warm_done or getattr(self, "kind", "easy") != "easy":
            return
        clean = hr15 is not None and (lost_s is _UNSET or lost_s is None or lost_s >= 15)
        if not self.warm_log or self.belt_s - self.warm_log[-1][0] >= 1.0:
            self.warm_log.append((self.belt_s, belt_mph or 0.0, hr15, clean))
        if self.belt_s < w.get("s_at", 150):
            return
        self.warm_done = True
        log = self.warm_log
        self.warm_log = []
        h0 = next((h for _, _, h, _ in log if h is not None), None)
        use = [i for i, (t, _, h, ok) in enumerate(log) if t >= 60 and ok and h is not None]
        if h0 is None or len(use) < 45:
            self.link_log.append(f"warm-up level: not fitted ({len(use)} clean seconds); start level {self.thr - 5:.0f} kept")
            return
        b0, tu, td, dr = w["b0"], w["tau_up"], w["tau_down"], w.get("drift", 0.0)

        def err(off):
            x, mv, prev, sims, e = h0, 0, log[0][0], [], 0.0
            for t, m, _, _ in log:
                dt = max(0.0, t - prev)
                prev = t
                if m > 0.6:
                    mv += dt
                    ss = off + b0 * m + dr * mv / 60
                else:
                    ss = 75.0
                x += (ss - x) * min(1.0, dt / (tu if ss > x else td))
                sims.append(x)
            for i in use:   # the strap's 15-s heart rate against the model's 15-s mean
                lo = max(0, i - 14)
                e += (sum(sims[lo:i + 1]) / (i + 1 - lo) - log[i][2]) ** 2
            return e

        best = min((err(o), o) for o in range(30, 111, 2))[1]
        off = min((err(best + k / 4), best + k / 4) for k in range(-8, 9))[1]
        if not 32 <= off <= 108:
            self.link_log.append(f"warm-up level: fit at the edge ({off:.1f}); start level {self.thr - 5:.0f} kept")
            return
        point = w["a"] + w["b"] * off
        shift = w.get("w", 1.0) * (point + 5 - self.thr_start)   # w: its say against the start rule's
        self.thr += shift
        self.warm_level = {"level": round(off, 1), "point": round(point, 1), "shift": round(shift, 1)}
        self.link_log.append(f"warm-up level {off:.1f} -> day's 0.85 point {point:.1f}: target moved {shift:+.1f} "
                             f"(start level was {self.thr_start - 5:.0f})")

    def _threshold(self, now, hr15, a1, a1_ok, a1_t, a1_drift, a1_hr=None):
        """A new alpha1 window (every 5 s): if clean, work out the heart rate that would put alpha1
        at the target, from this window's own heart rate, and smooth those into the target.

        A window describes the last 2 minutes, so its alpha1 belongs to the heart rate it
        measured (a1_hr), not the current one. Nudging the target by (alpha1 - target) each
        window lets it run ahead of alpha1. Matched instead:
        implied = a1_hr + (alpha1 - a1_target) / a1_slope, then an exponential average over
        a1_tau_s.

        Every window counts. A rising heart at higher rates reads alpha1 high (reads "easy" -> target
        up -> faster -> heart rises), so that is taken off first (a1_corrected), and a window whose
        heart rate moved a lot has a smaller say in the average (a1_weight). Numbers at A1_RISE_BETA /
        A1_TREND_T0. test_coach.ClosedLoop replays the runaway against a simulated heart.

        No flip jumps. A scheme that treated alpha1 as sitting at two levels and flipping between them
        moved the target by whole beats on single windows with no smoothing; with a repaired
        calculation alpha1 falls steadily with heart rate instead, so the target is smoothed."""
        if a1_t is None or a1_t == self.a1_seen:
            return
        step = (a1_t - self.a1_seen) if self.a1_seen is not None else 5.0
        self.a1_seen = self.last_win_t = a1_t
        # Warm-up readings: easy_day a1_warmup "off" (default) / "down" (only readings that lower it) /
        # "temper" (x a1_warmup_weight) / "on". Warm-up readings come from a heart far below the
        # target and still rising, and alpha1 there doesn't say how far the target is. So off by
        # default; the start target comes from the last workouts instead (the median of the last 3 ends).
        if self.phase not in ("warmup", "steps", "steady", "climb", "flat") or not a1_ok or a1 is None or a1_hr is None:
            return
        if a1_t - 120 < self.t_first:
            return   # standing-still beats from before the belt started are in it
        p = self.p
        a1 = a1_corrected(a1, a1_hr, getattr(self, "a1_trend", None))
        if A1_EARLY_ADJ and a1 is not None:   # early-workout offset (A1_EARLY_ADJ): minutes 3-12 of belt time
            m = self.belt_s / 60
            if 3 <= m <= 12:
                a1 += A1_EARLY_ADJ * (min(1.0, (m - 3) / 2) if m < 10 else (12 - m) / 2)
        wt = a1_weight(getattr(self, "a1_trend", None), a1_drift)
        early = A1_EARLY_WEIGHT if A1_EARLY_SPAN[0] <= self.belt_s / 60 < A1_EARLY_SPAN[1] else 1.0
        sw = getattr(self, "switch_at", None)   # windows spanning an incline switch read oddly (before then after the climb)
        if sw is not None and 0 <= now - sw < (p.get("a1_switch_s", 0) or 0):
            early *= p.get("a1_switch_weight", 1.0)
        if now < self.freeze_until:
            self.a1_med = round(a1, 2)   # shown, but it still describes the part before the change
            return                       # (or Claude set the target and alpha1 waits its turn)
        a = max(0.0, min(1.0, min(step, 30.0) / p["a1_tau_s"])) * wt
        lean = (a1 - p["a1_target"]) / p["a1_slope"]
        if self.phase == "warmup":
            mode = p.get("a1_warmup", "off")
            if mode == "off" or (mode == "down" and lean >= 0):
                self.a1_med = round(a1, 2)
                return
            if mode == "temper":
                a *= p.get("a1_warmup_weight", 0.3)
        self.a1_med = round(a1, 2)                     # the newest window (rise-corrected)
        self.a1_smooth = a1 if self.a1_smooth is None else self.a1_smooth + a * (a1 - self.a1_smooth)
        if self.phase == "climb" and abs(self.a1_smooth - p["a1_target"]) <= 0.05:
            self.climb_good_mph = self.target_mph   # the next climb starts here
        self.readings += 1
        cap = p.get("a1_extrap_max_bpm")
        if cap is not None:      # a reading far from the aim says which side, not how far (alpha1 flattens out
            lean = max(-cap, min(cap, lean))   # well below and above the threshold): see A1 extrapolation note
        implied = a1_hr + lean
        self.pending_implied.append((implied, wt))
        old = self.target()
        self.thr += a * early * (implied + 5 + self._ff() - self.thr)   # early readings: smaller say in the target only
        if self.target() != old:
            self.thr_moved = ("up" if self.target() > old else "down", now)

    def next_reading_s(self, now):
        """Seconds until the next alpha1 window closes (one every 20 s)."""
        if self.phase not in ("steady", "climb", "flat") or self.last_win_t is None:
            return None
        return max(0, int(self.last_win_t + 5 - now))

    def _remember(self, hr15):
        """Every 5 s of belt time: one point for the screen's 10-minute graph. Target is None in
        warm-up; implied is the newest alpha1 window's asked-for heart rate since the last point."""
        if self.belt_s - self.hist_at < GRAPH_STEP_S:
            return
        self.hist_at = self.belt_s
        tgt = round(self.thr - 5 - self._ff(), 1) if self.phase in ("steady", "climb", "flat") else None
        imp, iw = (round(self.pending_implied[-1][0], 1), round(self.pending_implied[-1][1], 2)) if self.pending_implied else (None, None)
        self.pending_implied = []
        self.history.append((round(self.belt_s), hr15, tgt, imp, iw))
        while self.history and self.history[0][0] < self.belt_s - GRAPH_S:
            self.history.pop(0)

    def _settled_ratio(self):
        """Climb speed / flat speed for the same heart rate at the same moment: next workout's climb start.
        Each part's last ratio_settle_s (the climb's only after CLIMB_SETTLE_S, past the switch's transient),
        whoever drove the belt (guidance and console presses count). The climb's speed is moved to the flat part's heart
        with the climbing gain, after taking off the drift between the two (RATIO_GAIN_15, RATIO_DRIFT)."""
        p, n = self.p, self.p["ratio_settle_s"]
        def last(ph, after=0.0):
            rows = [r for r in self.part_log if r[1] == ph]
            if not rows:
                return None
            end = rows[-1][0]
            rows = [r for r in rows if r[0] >= max(end - n, rows[0][0] + after)]
            if len(rows) < n * 0.6:
                return None
            k = len(rows)
            return sum(r[2] for r in rows) / k, sum(r[3] for r in rows) / k, sum(r[0] for r in rows) / k
        flat, climb = last("steady"), last("climb", CLIMB_SETTLE_S)
        if not flat or not climb or flat[0] <= 0:
            return None
        hr_c = climb[1] - RATIO_DRIFT * (climb[2] - flat[2]) / 60
        if abs(flat[1] - hr_c) > RATIO_MAX_ADJ_BPM:
            return None
        eq = climb[0] + (flat[1] - hr_c) / RATIO_GAIN_15
        r = eq / flat[0]
        return round(r, 3) if 0.3 <= r <= 1.0 else None

    def _part_speed(self, ph):
        """Average belt speed over the last switch_base_s of part ph (None if off or too little logged).
        Starting the climb from the last PI step (a few seconds old) rather than the recent average can
        put the climb speed well over where it settles."""
        n = self.p.get("switch_base_s", 0) or 0
        if n <= 0:
            return None
        rows = [r[2] for r in self.part_log if r[1] == ph and r[0] >= self.belt_s - n]
        if len(rows) < n * 0.5:
            return None
        return sum(rows) / len(rows)

    def _retake(self, now, belt_mph, belt_inc):
        """A new phase: the coach takes the belt back if the runner had it, from where it was left."""
        self.glide = None
        self.pi_u = self.pi_e = None   # the heart-rate PI restarts from the speed the phase begins with
        if self.mode == "guidance" and self.link_retry and not self.verify:
            self.retry_at = now           # a new phase: try the treadmill again at once
        if self.mode == "manual":
            self.mode = "auto"
            self.target_mph, self.target_inc, self.sent_at = r1(belt_mph), belt_inc, now
        self.pending = None

    def _start_warmup(self, now, belt_mph, belt_inc):
        self.target_mph = r1(belt_mph)
        self.target_inc = belt_inc
        self.sent_at = now
        self.last_reason = f"Warm-up: {self.p['warmup_mph']:.1f} mph"
        # [G1] Every workout starts on a level deck (a workout stopped seconds after
        # "incline 0" went out can leave the deck up). The console reports the incline it was last TOLD,
        # not where the deck is (it reads the new value the second the command goes out), so after a stop it
        # can say 0% with the deck raised. So the level command always goes out, and when the console
        # already says 0 it is told LEVEL_NUDGE_PCT first: a real change it can't ignore, downward from
        # any raised deck (test_coach.LevelAtStart).
        self.target_inc = 0.0
        out = self._schedule("incline", 0.0, now, f"Incline to 0%\nWarm-up speed {self.p['warmup_mph']:.1f} mph", watch=False)
        if self.pending:
            self.pending.update(then_speed=self.p["warmup_mph"])
            if belt_inc is None or abs(belt_inc) <= 0.05:
                self.pending["nudge"] = LEVEL_NUDGE_PCT
        self.target_mph = self.p["warmup_mph"]
        self.changed_at = now
        return out

    def _start_climb(self, now, belt_mph, belt_inc):
        p = self.p
        cur = self.target_mph or belt_mph
        base = self._part_speed("steady") or cur   # the flat part's recent average, not the last PI step
        mph = r1(max(self.floor_mph, min(cur, base * self.climb_ratio)))   # a percentage of the current speed
        self.target_inc = p["climb_incline"]
        text = f"Incline to {p['climb_incline']:g}%" + (f"\nSpeed to {mph:.1f} mph" if mph < r1(belt_mph) else "")
        self.last_reason = f"Climb: {p['climb_incline']:g}% incline, alpha1 sets the speed"
        out = self._schedule("incline", p["climb_incline"], now, text)
        if mph < r1(belt_mph):
            self.target_mph = mph
            if self.pending:
                self.pending["then_speed"] = mph
                self.pending["glide"] = True
        else:
            self.target_mph = r1(belt_mph)   # already at or under the climb speed: keep it, and expect it
        self.ff_until = now + COUNTDOWN_S + FF_HOLD_S
        self.changed_at = now
        self.switch_at = now + COUNTDOWN_S
        self.next_eval = now + self.every
        return out

    def _glide_tick(self, now, no_beats=False):
        """The speed following the deck after an incline switch, in 0.1-mph steps. A raise waits while the heart reading
        is untrusted, like any raise (the rule for every raise); a lowering goes on. No beats at all: the glide holds both ways (strap
        silent = hold). Steering restarts when the deck is there."""
        g = self.glide
        if self.mode != "auto":
            self.glide = None
            return []
        f = min(1.0, (now - g["t0"]) / g["T"])
        want = r1(g["a"] + (g["b"] - g["a"]) * f)
        out = []
        if no_beats or (want > (self.target_mph or 0) + 1e-9 and self._frozen()):
            # strap silent = hold, both ways (as everywhere else); a doubtful reading holds a raise only
            g["t0"] += now - getattr(self, "_glide_last", now)   # the glide's clock stops
            self.last_reason = "No heartbeat: holding speed" if no_beats else self._poor_text()
        elif abs(want - (self.target_mph or 0)) >= 0.05:
            self.last_reason = f"Speed following the incline: {want:.1f} on the way to {g['b']:.1f}"
            out = self._send("speed", want, now)
        self._glide_last = now
        if f >= 1.0 and abs((self.target_mph or 0) - g["b"]) < 0.05:
            self.glide = None
            self.pi_u = self.pi_e = None   # the PI starts from the speed the switch ends on
            self.next_eval = now
        return out

    def _resume(self, now, belt_mph, belt_inc):
        """Belt running again after a pause: put back what the coach had set."""
        if self.mode != "auto" or self.target_mph is None:
            return []
        self.sent_at = now
        out = []
        if self.target_inc is not None and abs(belt_inc - self.target_inc) > INC_TOL:
            out += self._schedule("incline", self.target_inc, now, f"Back to {self.target_inc:g}% incline", watch=False)
            if self.pending:
                self.pending["then_speed"] = self.target_mph
            return out
        if abs(belt_mph - self.target_mph) > SPEED_TOL:
            mph, self.target_mph = self.target_mph, r1(belt_mph)
            return self._change(mph, now, None, f"Back to {mph:.1f} mph", watch=False, free=True)
        return out

    # ---- signal trust ----------------------------------------------------------
    def _sig_update(self, now, dt, hr15, lost_s, hr5):
        """Once a second: is the heart reading to be believed? See the module docstring."""
        if lost_s is _UNSET:
            return
        self.sig_on = True
        p = self.p
        self.lost_s, self.hr_missing = lost_s, hr15 is None
        bad = False
        if lost_s is not None and lost_s < p["trust_lost_s"]:
            bad = True                                                # (a) a lost beat is inside the 15-s rate
        if hr15 is None:
            bad = True
        else:
            then = None
            for t, h, m in self.sig_hist:                             # the newest reading at least ~15 s old
                if t <= now - 14.5:
                    then = (t, h, m)
            if then and now - then[0] <= 20 and abs(hr15 - then[1]) > p["trust_jump_bpm"]:
                ch = (self.target_mph or 0.0) - (then[2] or 0.0)
                if not (hr15 > then[1] and ch >= 0.3 or hr15 < then[1] and ch <= -0.3):
                    bad = True                                        # (b) a real heart can't do that
            ref = self._trust_ref_hr()
            if ref and (abs(hr15 - ref / 2) <= p["trust_half_pct"] / 100 * ref / 2 or
                        abs(hr15 - ref * 2) <= p["trust_half_pct"] / 100 * ref * 2):
                bad = True                                            # (c) locked onto every other beat (or double)
            if hr5 is not None and abs(hr5 - hr15) > p["trust_rate_gap_bpm"]:
                bad = True                                            # (d) the 5-s and 15-s rates disagree
            self.sig_hist = [x for x in self.sig_hist if x[0] > now - 40] + [(now, hr15, self.target_mph)]
        if bad:
            self.clean_s = 0.0
            self.untrusted = True
            self.pi_u = self.pi_e = None                              # frozen: the PI accumulates nothing
        else:
            self.clean_s += dt
            if self.untrusted:
                if self.clean_s >= p["trust_clean_s"]:
                    self.untrusted = False
                    self.pi_u = self.pi_e = None                      # resumes from the belt's speed, no stored push
                    self.next_eval = now + p["pi_every_s"]
            elif hr15 is not None:
                self.trust_ref = [x for x in self.trust_ref if x[0] > now - 1800] + [(now, hr15)]
        if self.untrusted and self.phase != "warmup" and self.mode in ("auto", "guidance"):
            self.banner = (self._poor_text(), now + 2, "strap")

    def _trust_ref_hr(self):
        """Median of the trusted 15-s heart rates over the last minute of trusted readings (kept up to
        30 min, so a lock that lasts still has something to be measured against), or None."""
        if len(self.trust_ref) < 10:
            return None
        end = self.trust_ref[-1][0]
        vals = sorted(h for t, h in self.trust_ref if t >= end - 60)
        return vals[len(vals) // 2] if len(vals) >= 10 else None

    def _poor_text(self):
        if self.hr_missing:
            return "No heart reading: speed held"
        if self.lost_s is not None and self.lost_s < 60:
            return f"Strap lost a beat {int(self.lost_s)} s ago: speed held"
        return "Heart reading unsteady: speed held"

    def _hr_trend(self, now, hr, window):
        """bpm/s of the 15-s heart over the last `window` s (least squares on the readings the PI saw); 0 until 3."""
        h = getattr(self, "_hr_hist", None)
        if h is None:
            h = self._hr_hist = []
        h.append((now, hr))
        while h and h[0][0] < now - window:
            h.pop(0)
        if len(h) < 3:
            return 0.0
        mt = sum(t for t, _ in h) / len(h)
        mh = sum(v for _, v in h) / len(h)
        den = sum((t - mt) ** 2 for t, _ in h)
        return sum((t - mt) * (v - mh) for t, v in h) / den if den else 0.0

    # ---- climb prediction (easy_day "climb_predict", off unless set) -----------------------------
    # On the climb each mph moves the heart more than on the flat, and it answers late, rises and falls at different
    # speeds, so the PI on the measured heart keeps pushing after the change it already made is on its way: a
    # see-saw. Gentler gains (climb_pi_scale) cut speed changes but lose heart-on-target. This is a Smith predictor:
    # an internal first-order model of the heart's answer to the belt the coach has run (asymmetric lags, dead time,
    # the deck's tilt), and the PI steers on
    #   measured heart + w x (model's heart ahead_s from now - model's heart as the 15-s reading sees it now),
    # i.e. the measured heart plus what is still to come from speeds already run. The model's level never matters, only
    # that difference, so a wrong day offset or drift costs nothing. The model only reads the belt; it never sends or
    # holds anything, so the lost-beat freeze, the glide, the bug guard and every other rule are untouched.
    # PM_DEFAULTS are round, made-up example numbers; set your own under easy_day "climb_predict".
    PM_DEFAULTS = {"bpm_per_mph": 15.0, "bpm_per_mph_15": 25.0, "bpm_15": -10.0, "tau_up": 60.0, "tau_down": 120.0,
                   "dead_s": 10.0, "deck_s_per_pct": 1.0, "meas_s": 15.0, "ahead_s": 10.0, "w": 1.0,
                   "kp_scale": 1.0, "ki_scale": 1.0, "from_s": 0.0}

    def _pm_cfg(self):
        c = self.p.get("climb_predict")
        if not c or (isinstance(c, dict) and c.get("on") is False):
            return None
        return {**self.PM_DEFAULTS, **(c if isinstance(c, dict) else {})}

    def _pm_ss(self, cp, mph, deck):
        if mph is None or mph <= 0.6:
            return 0.0
        k = max(0.0, min(1.0, deck / 15.0))
        return cp["bpm_per_mph"] * mph + (cp["bpm_per_mph_15"] - cp["bpm_per_mph"]) * mph * k + cp["bpm_15"] * k

    @staticmethod
    def _pm_lag(x, s, dt, cp):
        tau = cp["tau_up"] if s > x else cp["tau_down"]
        return x + (s - x) * (1.0 - math.exp(-dt / max(1.0, tau)))

    def _pm_in(self, t, now_ss):
        """The model's input (steady-state heart of the belt then) at time t; after the newest sample: now_ss."""
        h = self._pm_hist
        if t >= h[-1][0]:
            return now_ss
        v = h[0][1]
        for ht, hv in h:
            if ht > t:
                break
            v = hv
        return v

    def _pm_update(self, now, dt, belt_mph, belt_inc):
        cp = self._pm_cfg()
        if not cp or belt_mph is None:
            return
        inc = belt_inc or 0.0
        if getattr(self, "_pm_x", None) is None:
            self._pm_deck = inc
            s = self._pm_ss(cp, belt_mph, inc)
            self._pm_x, self._pm_hist, self._pm_meas = s, [(now, s)], [(now, s)]
            return
        r = dt / cp["deck_s_per_pct"] if cp["deck_s_per_pct"] > 0 else 1e9   # the deck tilts about 1% a second
        self._pm_deck = inc if abs(inc - self._pm_deck) <= r else self._pm_deck + r * (1 if inc > self._pm_deck else -1)
        s = self._pm_ss(cp, belt_mph, self._pm_deck)
        self._pm_hist.append((now, s))
        keep = now - cp["dead_s"] - 5.0
        while len(self._pm_hist) > 2 and self._pm_hist[1][0] <= keep:
            self._pm_hist.pop(0)
        if dt > 0:
            self._pm_x = self._pm_lag(self._pm_x, self._pm_in(now - cp["dead_s"], s), dt, cp)
        self._pm_meas.append((now, self._pm_x))
        while self._pm_meas and self._pm_meas[0][0] <= now - cp["meas_s"]:
            self._pm_meas.pop(0)

    def _pm_to_come(self, cp):
        """bpm the heart has still to come: model heart ahead_s from now (the belt held where it is) minus the model's
        heart as the 15-s reading sees it now. 0 until the model has run."""
        if getattr(self, "_pm_x", None) is None or not self._pm_meas:
            return 0.0
        now, s_now = self._pm_hist[-1]
        x = self._pm_x
        for i in range(1, int(round(cp["ahead_s"])) + 1):
            x = self._pm_lag(x, self._pm_in(now + i - cp["dead_s"], s_now), 1.0, cp)
        seen = sum(v for _, v in self._pm_meas) / len(self._pm_meas)
        return x - seen

    def _frozen(self):
        """Untrusted heart reading: no heart-driven change, and nothing from the clock that raises."""
        return self.sig_on and self.untrusted

    def _guard(self, mph, old):
        """Every speed command passes here (unless free). -> the speed to send, or None to send nothing:
        a raise while frozen. Lowering is never held back."""
        if old is not None and mph > old + 1e-9 and self._frozen():
            self.last_reason = self._poor_text()
            return None
        return mph

    def _due(self, now, belt_mph):
        """A countdown ran out: send it, unless it is a raise and the signal went untrusted meanwhile."""
        pend, self.pending = self.pending, None
        if pend["kind"] == "speed" and not pend.get("free") and self._frozen() and pend["value"] > (belt_mph or 0) + SPEED_TOL:
            self.target_mph = r1(belt_mph)
            self.last_reason = self._poor_text()
            return []
        if (pend["kind"] == "incline" and pend.get("then_speed") and not pend.get("free") and self._frozen()
                and pend["then_speed"] > (belt_mph or 0) + SPEED_TOL):
            # the incline goes on time, the speed-up riding with it waits like any raise (a strap that
            # loses a beat during the climb's-end countdown must not send a speed-up untrusted)
            pend = dict(pend, then_speed=None)
            self.target_mph = r1(belt_mph)
            self.pi_u = self.pi_e = None
        self.pending = pend
        out = self._send(pend["kind"], pend["value"], now)
        self.pending = None
        return out

    def _change(self, mph, now, direction, text=None, watch=True, free=False):
        """free: restoring what was already set (warm-up start, back after a pause): no guard."""
        old = self.target_mph
        if not free:
            mph = self._guard(mph, old)
            if mph is None:
                return []
        self.target_mph = mph
        self.changed_at = now
        if direction:
            self.changes += 1   # heart-driven changes (the screen counts these)
            self.banner = (f"{'▼' if direction == 'down' else '▲'} {self.last_reason}", now + BANNER_S, direction)
        if self.mode == "guidance":
            return [("beep", 1)]
        if old is None or abs(mph - old) > 0.5 + 1e-9:
            word = "Speeding up" if old is not None and mph > old else "Slowing down"
            return self._schedule("speed", mph, now, text or f"{word} to {mph:.1f} mph", watch, free)
        return self._send("speed", mph, now)

    def _schedule(self, kind, value, now, text, watch=True, free=False):
        """Countdown, then send. watch: a console press during it hands control to the runner (off for
        the start and resume countdowns, while the belt is still settling at 0.5 mph)."""
        if self.mode == "guidance":
            return [("beep", 1)]
        self.pending = {"kind": kind, "value": value, "due": now + COUNTDOWN_S, "text": text,
                        "from": self.belt if watch else (None, None), "free": free}
        return []   # the listener beeps once a second while the countdown runs

    def _send(self, kind, value, now):
        self.sent_at = now
        bm, bi = self.belt
        if kind == "speed":
            ramp = abs(value - (bm or 0)) * RAMP_S_PER_MPH
        else:
            ramp = abs(value - (bi or 0)) * RAMP_S_PER_PCT
            if self.pending and self.pending.get("then_speed"):
                ramp = max(ramp, abs(self.pending["then_speed"] - (bm or 0)) * RAMP_S_PER_MPH)
        self.grace_until = max(self.grace_until, now + GRACE_S + ramp)
        if kind == "speed":
            self.target_mph = value
            self.max_mph = max(self.max_mph, value)
        else:
            self.target_inc = value
        out = [(kind, value)]
        if kind == "incline" and self.pending and self.pending.get("nudge") is not None:
            out = [("incline", self.pending["nudge"]), (kind, value)]   # level-at-start (_start_warmup)
        gs = self.p.get("deck_glide_s", 0) or 0
        if (kind == "incline" and self.pending and self.pending.get("then_speed") and self.pending.get("glide")
                and gs > 0 and self.mode == "auto" and bm):
            # The speed changes in ~3 s while the deck takes far longer, so the effort would drop (or, at
            # the climb's end, jump) for the whole tilt. The speed now follows the deck: deck_glide_s for 15%.
            T = gs * abs(value - (bi or 0)) / 15.0
            if T >= 2:
                self.glide = {"a": r1(bm), "b": self.pending["then_speed"], "t0": now, "T": T}
                self._glide_last = now
                self.target_mph = r1(bm)
                self.last_sent = list(out)
                return out
        if self.pending and self.pending.get("then_speed"):
            out.append(("speed", self.pending["then_speed"]))
            self.target_mph = self.pending["then_speed"]
            self.max_mph = max(self.max_mph, self.target_mph)
        self.last_sent = list(out)
        return out
