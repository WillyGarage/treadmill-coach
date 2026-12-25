"""HIIT day: alpha1 and heart rate drive interval workouts. Pure logic like coach.py: a listener
feeds it once a second and carries out what it returns; test_hiit.py and sim_coach.hiit_walk
drive it with made-up readings. Every number is in the settings file's "hiit_day" section
(coaching.example.json); the defaults below are round, made-up examples, not advice.

A 4x4-style interval plan with per-interval learning: what the first interval shows decides how
the second one is run.

Carry-ins (coach-state.json "hiit", saved after each session): hard target heart rate (150, an
example; 145 for the first sessions, which use an easier plan) and interval 1's start speed
(6.0 mph, an example).

  warm-up   warmup_s (300; 480 for the first two sessions): the belt to 4.0 mph, then once the
            heart reaches the easy target - 5 the easy-day coach (alpha1 0.85 -> target heart,
            5-s heart-rate PI) steers. Then a 30-s pickup at 5.0 mph.
  interval  interval_s (240). Countdown, belt to the start speed. Holds that speed until the heart
            reaches target - band_below (3); if it hasn't after nudge_after_s (120), +0.3 mph once.
            Then the easy day's 5-s heart-rate PI holds the (fixed) hard target. Records the speed
            holding the target at the end (average of the last minute), the time to reach the band, and the heart rate where
            alpha1 stays under 0.5 for a minute (median of the last 12 windows; their mean window heart
            rate: the second threshold).
  recovery  belt to recovery_mph (2.0, a slow walk) with a countdown. Ends when the heart is at or
            under the easy target AND the newest alpha1 window is at least 0.75. Over recovery_max_s
            (300): recovery isn't happening, so the session goes to the cool-down.
  next      start speed = last interval's end speed (+0.2 if the band took over 90 s); target =
            average of the target and (second-threshold heart + 2) when a crossing was seen.
            Fatigue ends the session early (cool-down instead of another interval): an end speed
            0.4 mph or more under the previous interval's, or a recovery 1.5x the first one's.
  cool-down after the last interval (4; 3 for the first sessions) or an early end: belt to 4.0, the
            easy-day coach steers for cooldown_s (300) and keeps steering until STOP.
Carry-outs: final target (only if alpha1 taught it something), interval 1's end speed, +0.1 mph
when every interval ran and every recovery took quick_recovery_s (180) or less.

Safety is the easy day's: countdowns before big changes, any console speed/incline key = the
runner's until the next phase, pause holds and resume puts it back, strap silent = hold,
never starts or stops the belt. So is its signal trust (coach.py "Signal trust"): while the heart reading
is untrusted the speed is held, nothing steers or nudges, and the pickup, interval and cool-down starts
that would raise the speed wait; the end of an interval (into recovery) still happens on time.
"""
from coach import EasyCoach, _UNSET, CMD_MAX_MPH, GRACE_S, SPEED_TOL, INC_TOL, GRAPH_S, GRAPH_STEP_S, r1, mmss

HIIT_DEFAULTS = {"hard_target_bpm": 150, "hard_target_easy_start_bpm": 145, "start_mph": 6.0,
                 "warmup_s": 300, "warmup_easy_start_s": 480, "pickup_mph": 5.0, "pickup_s": 30,
                 "interval_s": 240, "band_below": 3, "nudge_after_s": 120, "nudge_mph": 0.3,
                 "recovery_mph": 2.0, "recovery_a1": 0.75, "recovery_max_s": 300, "vt2_windows": 12,
                 "slow_band_s": 90, "slow_band_add_mph": 0.2, "vt2_a1": 0.5, "vt2_above": 2,
                 "fatigue_drop_mph": None, "fatigue_recovery_x": 1.5, "intervals": 4,
                 "intervals_easy_start": 3, "cooldown_s": 300, "cooldown_mph": 4.0,
                 "quick_recovery_s": 180, "progression_mph": 0.1, "ramp_add_mph": 0.8}

STEERED = ("easy", "interval", "cooldown")       # phases the 5-s heart-rate PI runs in
A1_LEARNS = ("easy", "cooldown")                 # phases where alpha1 moves the easy target


class HiitCoach(EasyCoach):
    kind = "hiit"

    def __init__(self, cfg, now, state=None, threshold=None, guidance=False):
        super().__init__(cfg, now, threshold=threshold, guidance=guidance)
        self.h = {**HIIT_DEFAULTS, **cfg.get("hiit_day", {})}
        st = state or {}
        self.sessions = int(st.get("sessions", 0))
        self.easy_start = self.sessions == 0 if "easy_start" not in self.h else bool(self.h["easy_start"])
        h = self.h
        self.hard = float(st.get("target") or (h["hard_target_easy_start_bpm"] if self.easy_start else h["hard_target_bpm"]))
        self.hard_start = self.hard
        self.learned = bool(st.get("target"))
        self.next_mph = float(st.get("start_mph") or h["start_mph"])
        self.n_planned = h["intervals_easy_start"] if self.easy_start else h["intervals"]
        self.warmup_total = h["warmup_easy_start_s"] if self.sessions < 2 else h["warmup_s"]
        self.k = 0                    # interval number (1-based once the first starts)
        self.phase_at = 0.0           # belt_s when the current phase began
        self.rounds = []              # one dict per interval: start/end mph, band_s, vt2_hr, recovery_s, target
        self.in_band = False
        self.nudged = False
        self.end_reason = None        # why the session ended early (fatigue / not recovering)
        self.vt2_buf = []             # this interval's last minute of alpha1 windows (second threshold)
        self.int_speeds = []          # (belt_s, mph) once the heart is in range: the settled speed

    # ---- numbers ---------------------------------------------------------------------------
    def easy_target(self):
        return round(self.thr - 5)

    def steer_target(self):
        """What the heart is being steered to right now (or what ends this phase)."""
        if self.phase == "interval":
            return round(self.hard)
        return self.easy_target()

    def target(self):
        return self.steer_target()

    # ---- what the screen shows ----------------------------------------------------------
    def view(self, now):
        v = super().view(now)
        h, p = self.h, self.p
        n = self.n_planned
        v.update(kind="hiit", interval=self.k, intervals=n, hard_target=round(self.hard),
                 easy_target=self.easy_target(), rounds=[dict(r) for r in self.rounds],
                 target_hr=self.steer_target(), phase_s=int(self.belt_s - self.phase_at))
        lo = self.steer_target()
        v["aim_lo"], v["aim_hi"] = lo - 2, lo + 2
        v["timeline"] = self._timeline()
        v["total_s"] = max(v["timeline"][-1][2], int(self.belt_s) + 30)
        left = lambda total: mmss(total - (self.belt_s - self.phase_at))
        if self.phase == "warmup":
            v["next"] = f"Interval 1 of {n}\nin {left(self.warmup_total + h['pickup_s'])}"
        elif self.phase == "easy":
            v["next"] = f"Pickup to {h['pickup_mph']:.1f}, then\ninterval 1 in {left(self.warmup_total)}"
        elif self.phase == "pickup":
            v["next"] = f"Interval 1 of {n} in {left(h['pickup_s'])}"
        elif self.phase == "interval":
            v["next"] = (f"Recovery in {left(h['interval_s'])}" if self.k < n else f"Cool-down in {left(h['interval_s'])}")
        elif self.phase == "recovery":
            v["next"] = f"Interval {self.k + 1} when heart {self.easy_target()}\nand alpha1 {h['recovery_a1']:g}"
        elif self.phase == "cooldown":
            done = self.belt_s - self.phase_at >= h["cooldown_s"]
            v["next"] = "Press STOP when you're done" if done else f"Cool-down: {left(h['cooldown_s'])} left"
        return v

    def _timeline(self):
        """[(name, start, end)] in belt seconds: what happened so far, the rest as planned
        (recoveries planned at 2.5 min)."""
        h, REC = self.h, 150
        first = self.rounds[0]["start_s"] if self.rounds else self.warmup_total + h["pickup_s"]
        segs = [("Warm-up", 0, first)]
        for r in self.rounds:
            end = r["end_s"] or r["start_s"] + h["interval_s"]
            segs.append((f"Int {r['k']}", r["start_s"], end))
            if r.get("rec_end_s"):
                segs.append(("Rec", end, r["rec_end_s"]))
            elif r["end_s"] and self.phase == "recovery":
                segs.append(("Rec", end, max(end + REC, self.belt_s + 10)))
        t = segs[-1][2]
        if self.phase == "cooldown":
            segs.append(("Cool-down", self.phase_at, max(self.phase_at + h["cooldown_s"], self.belt_s + 30)))
            return segs
        for k in range(len(self.rounds) + 1, self.n_planned + 1):
            if segs[-1][0].startswith("Int"):
                segs.append(("Rec", t, t + REC))
                t += REC
            segs.append((f"Int {k}", t, t + h["interval_s"]))
            t += h["interval_s"]
        segs.append(("Cool-down", t, t + h["cooldown_s"]))
        return segs

    SNAP = EasyCoach.SNAP + ("hard", "hard_start", "learned", "next_mph", "k", "phase_at", "rounds", "in_band",
                             "nudged", "sessions", "easy_start", "n_planned", "warmup_total", "end_reason")

    def snapshot(self, now):
        d = super().snapshot(now)
        d["kind"] = "hiit"
        return d

    def carry_out(self):
        """coach-state.json "hiit" for next week (the listener saves it when the session ends)."""
        h = self.h
        out = {"sessions": self.sessions + (1 if self.rounds else 0)}
        learned = self.learned or any(r.get("vt2_hr") for r in self.rounds)
        if learned:
            out["target"] = round(self.hard, 1)
        if self.rounds and self.rounds[0].get("end_mph"):
            s1 = self.rounds[0]["end_mph"]
            recs = [r.get("recovery_s") for r in self.rounds if r.get("recovery_s") is not None]
            all_ran = len(self.rounds) >= self.n_planned and not self.end_reason
            if all_ran and recs and all(x <= h["quick_recovery_s"] for x in recs):
                s1 = r1(s1 + h["progression_mph"])
            out["start_mph"] = r1(s1)
        return out

    # ---- one tick --------------------------------------------------------------------------
    def tick(self, now, belt_mph, belt_inc, moving, hr15, a1, a1_ok, strap_gap, a1_hr=None, a1_t=None,
             a1_drift=None, hr_slope=None, lost_s=_UNSET, hr5=None, a1_trend=None):
        out = []
        dt = max(0.0, now - self.last_t)
        self.last_t = now
        if self.mode == "done":
            return out
        self.belt = (belt_mph, belt_inc)
        if not moving:
            self.was_moving = False
            self.pending = None
            if self.mode == "auto" and self.started:
                self.last_reason = "Belt paused: press GO and the coach puts the speed back"
            return out
        resumed = self.started and not self.was_moving
        self.was_moving = True
        self.belt_s += dt
        if self.mode == "auto":
            self.auto_s += dt
        if self.phase in STEERED or self.phase == "recovery":
            self.steady_s += dt
        out += self._link(now, dt, belt_mph, belt_inc)   # a missed reply / refusal is transient (coach.failed)
        if a1 is not None:
            self.a1_raw = round(a1, 2)
        self.a1_trend = a1_trend
        self._threshold(now, hr15, a1, a1_ok, a1_t, a1_drift, a1_hr)
        self._remember(hr15)
        self._sig_update(now, dt, hr15, lost_s, hr5)

        if not self.started:
            self.started = True
            self.next_eval = now + self.every
            return out + self._start_warmup(now, belt_mph, belt_inc)
        if resumed:
            out += self._resume(now, belt_mph, belt_inc)

        # ---- phase changes ----
        ph = self.belt_s - self.phase_at
        h = self.h
        if self.phase == "warmup":
            hr_ready = hr15 is not None and hr15 >= self.warm_end_hr() and self.belt_s >= self.p["warmup_min_s"]
            if hr_ready or self.belt_s >= self.warmup_total:
                self.phase = "easy"     # same clock: warm-up time counts from the start
                self._retake(now, belt_mph, belt_inc)
                self.next_eval = now
                self.last_reason = "Warm-up: alpha1 steering"
        if self.phase in ("warmup", "easy") and self.belt_s >= self.warmup_total:
            go = self._enter(now, belt_mph, belt_inc, "pickup")
            if go is not None:   # None: postponed (strap signal poor)
                return out + go
        if self.phase == "pickup" and ph >= h["pickup_s"]:
            go = self._enter(now, belt_mph, belt_inc, "interval")
            if go is not None:
                return out + go
        if self.phase == "interval" and ph >= h["interval_s"]:
            return out + self._end_interval(now, belt_mph, belt_inc)
        if self.phase == "recovery":
            r = self.rounds[-1]
            a1_back = self.a1_raw is None or self.a1_raw >= h["recovery_a1"]
            if hr15 is not None and not self._frozen() and hr15 <= self.easy_target() and a1_back and self._fresh_window(r):
                go = self._end_recovery(now, belt_mph, belt_inc, ph)
                if go is not None:
                    return out + go
            if ph >= h["recovery_max_s"]:
                r["recovery_s"] = round(ph)
                r["rec_end_s"] = round(self.belt_s)
                self.end_reason = f"heart still {hr15} after {mmss(ph)} of recovery"
                return out + self._enter(now, belt_mph, belt_inc, "cooldown")

        if self.cmd_speed is not None:   # an outside operator's one-off speed
            return out + self._command_speed(now)

        # ---- countdown running ----
        if self.pending:
            fm, fi = self.pending["from"]
            if self.mode == "auto" and (fm is not None and abs(belt_mph - fm) > SPEED_TOL or
                                        fi is not None and abs(belt_inc - fi) > INC_TOL):
                self.mode, self.pending = "manual", None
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
        if self.mode not in ("auto", "guidance") or self.phase not in STEERED:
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

        # ---- interval: hold the start speed until the heart is near the target ----
        if self.phase == "interval" and not self.in_band:
            r = self.rounds[-1]
            if hr15 >= self.hard - h["band_below"]:
                self.in_band = True
                r["band_s"] = round(ph)
                self.pi_u = self.pi_e = None
                self.next_eval = now
            else:
                if ph >= h["nudge_after_s"] and not self.nudged:
                    self.nudged = True
                    new = r1((self.target_mph or belt_mph) + h["nudge_mph"])
                    self.last_reason = f"Heart {hr15} not up to {round(self.hard) - h['band_below']} after 2 min: +{h['nudge_mph']:g} mph"
                    return out + self._change(new, now, None)
                self.last_reason = f"Interval {self.k}: heart {hr15} rising to {round(self.hard)}"
                return out

        if self.phase == "interval" and self.target_mph is not None:
            self.int_speeds.append((self.belt_s, self.target_mph))
        # ---- 5-s heart-rate PI (as the easy day) toward this phase's target ----
        return out + self._pi(now, hr15, belt_mph, self.steer_target() if self.phase == "interval" else self.thr - 5)

    def command(self, cmd, arg=None, now=0.0, mins=None, why=None):
        """As the easy day's; "target" during an interval sets the interval target (the rest of the
        session), otherwise the easy target."""
        if (cmd or "").strip().lower() == "target" and self.phase == "interval" and self.mode != "done":
            self._why = " ".join(str(why).split())[:60] if why else None
            try:
                bpm = float(arg)
            except (TypeError, ValueError):
                return self._cmd_log("target", arg, False, f"couldn't read '{arg}'")
            if not 80 <= bpm <= 190:
                return self._cmd_log("target", arg, False, f"target {bpm:g} is outside 80-190")
            self.hard = bpm
            return self._cmd_log("target", arg, True, f"interval target {round(bpm)}", f"Claude: interval target {round(bpm)}", now)
        return super().command(cmd, arg, now, mins, why)

    # ---- helpers -------------------------------------------------------------------------
    def _pi(self, now, hr15, belt_mph, target):
        p = self.p
        if now < self.next_eval:
            return []
        self.next_eval = now + p["pi_every_s"]
        cur = r1(self.target_mph if self.target_mph is not None else belt_mph)
        e = hr15 - target
        if self.pi_u is None or self.pi_e is None:
            self.pi_u, self.pi_e = cur if self.pi_u is None else self.pi_u, e
        self.pi_u = max(self.floor_mph, self.pi_u - p["kp"] * (e - self.pi_e) - p["ki"] * e * p["pi_every_s"])
        self.pi_e = e
        want = max(cur - p["max_step_mph"], min(cur + p["max_step_mph"], self.pi_u))
        want = min(want, CMD_MAX_MPH)   # as the Jog: stay at the bug guard instead of being refused
        new = r1(want) if abs(want - cur) >= p.get("pi_deadband_mph", 0.0) else cur   # as the Jog (coach.py)
        tgt = round(target)
        if new == cur:
            self.last_reason = f"heart {hr15}, target {tgt}: holding"
            return []
        self.last_reason = f"heart {hr15}, target {tgt}: {'faster' if new > cur else 'slower'}"
        self.last_dir = ("up" if new > cur else "down", now)
        return self._change(new, now, None)

    def _fresh_window(self, r):
        """The newest alpha1 window must have started after the interval ended, else it still
        mostly measures the interval (a 2-minute window)."""
        return self.last_win_t is None or self.a1_raw is None or self.belt_s - r["end_s"] >= 60

    def _enter(self, now, belt_mph, belt_inc, phase):
        """Start a phase: countdown + speed for it."""
        h = self.h
        if phase in ("pickup", "interval"):
            start = h["pickup_mph"] if phase == "pickup" else self.next_mph
            if self._frozen() and r1(start) > (self.target_mph or 0.0) + 1e-9:
                self.last_reason = self._poor_text()   # postponed: the phase starts when the strap can be trusted
                return None
        self._retake(now, belt_mph, belt_inc)
        self.phase, self.phase_at = phase, self.belt_s
        self.in_band, self.nudged, self.vt2_buf, self.int_speeds = False, False, [], []
        if phase == "pickup":
            self.last_reason = f"Pickup: {h['pickup_mph']:.1f} mph for {h['pickup_s']} s"
            return [("beep", 2)] + self._change(r1(h["pickup_mph"]), now, None, f"Pickup\nSpeed to {h['pickup_mph']:.1f} mph")
        if phase == "interval":
            self.k += 1
            mph = r1(self.next_mph)
            self.rounds.append({"k": self.k, "start_s": round(self.belt_s), "start_mph": mph, "target": round(self.hard),
                                "band_s": None, "vt2_hr": None, "end_mph": None, "end_s": None, "recovery_s": None})
            self.last_reason = f"Interval {self.k} of {self.n_planned}: {mph:.1f} mph, target heart {round(self.hard)}"
            return [("beep", 2)] + self._change(mph, now, None, f"Interval {self.k} of {self.n_planned}\nSpeed to {mph:.1f} mph")
        if phase == "recovery":
            self.last_reason = f"Recovery at {h['recovery_mph']:.1f} mph"
            return [("beep", 2)] + self._change(r1(h["recovery_mph"]), now, None, f"Recovery\nSpeed to {h['recovery_mph']:.1f} mph")
        if phase == "cooldown":
            self.next_eval = now
            why = f" ({self.end_reason})" if self.end_reason else ""
            self.last_reason = f"Cool-down{why}: alpha1 steering until STOP"
            mph = r1(h["cooldown_mph"])
            return [("beep", 2)] + self._change(mph, now, None, f"Cool-down\nSpeed to {mph:.1f} mph")
        return []

    def _end_interval(self, now, belt_mph, belt_inc):
        h = self.h
        r = self.rounds[-1]
        # the speed that held the target: average over the interval's last minute (the PI moves it
        # every 5 s, so the last instant alone is noisy)
        last = [m for t, m in self.int_speeds if t >= self.belt_s - 60]
        r["end_mph"] = r1(sum(last) / len(last)) if last else r1(self.target_mph or belt_mph)
        r["end_s"] = round(self.belt_s)
        # decide the next interval from this one
        nxt = r1(r["end_mph"] + h["ramp_add_mph"])   # start above the held speed so the heart gets there fast
        if r["band_s"] is None or r["band_s"] > h["slow_band_s"]:
            nxt = r1(nxt + h["slow_band_add_mph"])
        self.next_mph = nxt
        if r.get("vt2_hr"):
            self.hard = (self.hard + r["vt2_hr"] + h["vt2_above"]) / 2
        if self.k >= self.n_planned:          # the plan is done: no fatigue verdict needed
            return self._enter(now, belt_mph, belt_inc, "cooldown")
        # Off by default (None): needing a slower speed each interval for the same heart rate is
        # normal drift, and in simulation this rule ended most sessions early. Recovery decides.
        if h["fatigue_drop_mph"] is not None and len(self.rounds) >= 2 and self.rounds[-2].get("end_mph") and \
                r["end_mph"] <= self.rounds[-2]["end_mph"] - h["fatigue_drop_mph"] + 1e-9:
            self.end_reason = (f"needed {self.rounds[-2]['end_mph']:.1f} -> {r['end_mph']:.1f} mph for the same heart rate")
            return self._enter(now, belt_mph, belt_inc, "cooldown")
        return self._enter(now, belt_mph, belt_inc, "recovery")

    def _end_recovery(self, now, belt_mph, belt_inc, ph):
        h = self.h
        r = self.rounds[-1]
        r["recovery_s"], r["rec_end_s"] = round(ph), round(self.belt_s)
        first = self.rounds[0].get("recovery_s")
        if len(self.rounds) >= 2 and first and ph >= h["fatigue_recovery_x"] * first:
            self.end_reason = f"recovery took {mmss(ph)} vs {mmss(first)} the first time"
            return self._enter(now, belt_mph, belt_inc, "cooldown")
        return self._enter(now, belt_mph, belt_inc, "interval")

    def _threshold(self, now, hr15, a1, a1_ok, a1_t, a1_drift, a1_hr=None):
        """Easy phases: alpha1 moves the easy target exactly as the easy day does. Intervals: record
        the heart rate where alpha1 first drops through 0.5 (window mean heart rate)."""
        if a1_t is None or a1_t == self.a1_seen:
            return
        if self.phase == "interval" and a1_ok and a1 is not None and a1_hr is not None:
            # the second threshold: alpha1 STAYS under 0.5 for a minute; single
            # windows swing +-0.2, so one low window is noise. Median of the last
            # minute's windows, heart = their mean window heart rate.
            r = self.rounds[-1] if self.rounds else None
            if r is not None and self.belt_s - self.phase_at >= 60:
                self.vt2_buf = (self.vt2_buf + [(a1, a1_hr)])[-self.h["vt2_windows"]:]
                vals = sorted(x[0] for x in self.vt2_buf)
                if r.get("vt2_hr") is None and len(self.vt2_buf) >= self.h["vt2_windows"] and \
                        vals[len(vals) // 2] <= self.h["vt2_a1"]:
                    r["vt2_hr"] = round(sum(x[1] for x in self.vt2_buf) / len(self.vt2_buf), 1)
        if self.phase in A1_LEARNS:
            saved = self.phase
            self.phase = "steady"           # the easy day's rules, unchanged
            try:
                super()._threshold(now, hr15, a1, a1_ok, a1_t, a1_drift, a1_hr)
            finally:
                self.phase = saved
        else:
            self.a1_seen = self.last_win_t = a1_t

    def next_reading_s(self, now):
        if self.last_win_t is None or self.phase in ("warmup",):
            return None
        return max(0, int(self.last_win_t + 5 - now))

    def _remember(self, hr15):
        if self.belt_s - self.hist_at < GRAPH_STEP_S:
            return
        self.hist_at = self.belt_s
        tgt = float(self.steer_target()) if self.phase != "warmup" else None
        imp, iw = (round(self.pending_implied[-1][0], 1), round(self.pending_implied[-1][1], 2)) if self.pending_implied else (None, None)
        self.pending_implied = []
        self.history.append((round(self.belt_s), hr15, tgt, imp, iw))
        while self.history and self.history[0][0] < self.belt_s - GRAPH_S:
            self.history.pop(0)
