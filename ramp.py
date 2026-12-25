"""Max test: a maximal ramp test, run only when the runner picks it explicitly. Pure
logic like hiit.py: a listener feeds it once a second and carries out what it returns; test_ramp.py
and sim_coach.ramp_walk drive it with made-up readings. Numbers are in the settings file's "ramp"
section (coaching.example.json).

  warm-up   warmup_s (480): 4.0 mph at 0% for 7 min 30 s, then 6.0 mph at 0% for the last 30 s.
  ramp      speed 6.0 mph, incline 1%, +1% at each full minute. Once 15% has been held for a full minute,
            +0.3 mph per minute with the incline held at 15%, never above 8.0 mph (then it holds).
            Every step has the usual 3-s countdown and beeps first (the listener beeps the countdown).

The test ends for good, for this workout, when:
  - the belt stops (STOP or the key): normal ending, nothing is sent
  - the runner changes the speed or incline on the console (the same check as the easy-day and HIIT coaches: the
    belt is more than 0.05 mph / 0.25 % off what was sent, once the belt has had time to get there):
    in the ramp the coach sends incline 0 once and never touches the speed; in the warm-up it just lets go
  - the strap's heart rate has been missing over 10 s in the ramp, or the ramp runs 20 min: speed 2.0, incline 0
  - no heartbeat from the strap when the warm-up's 6.0 mph pickup is due: cancelled there, nothing sent
  - readings stopped for over 10 s (ticks missed): the same as a missing strap in the ramp, a plain let-go in warm-up
After the end the coach returns nothing, ever. A listener restart (restore) is a gap: the test is over
and hands off, never a restart or a continuation, so a restart in the warm-up cannot jump the belt to 6.0.

Not built (on purpose): no irregular-beat detector exists in this repo, so there is no such stop; no
resume; no speed or incline above capture_all.MAX_MPH / MAX_INCLINE; nothing starts or stops the belt.
"""
from coach import EasyCoach, GRACE_S, SPEED_TOL, INC_TOL, CMD_MAX_MPH, LINK_VERIFY_S, RAMP_S_PER_MPH, RAMP_S_PER_PCT, r1, mmss

MAX_INCLINE = 15.0   # same as capture_all.MAX_INCLINE (the bug guard): a step can never ask for more
GAP_S = 10           # ticks further apart than this (stalled readings): the test is over

RAMP_DEFAULTS = {"warmup_mph": 4.0, "warmup_s": 480, "pickup_mph": 6.0, "pickup_s": 30,
                 "ramp_mph": 6.0, "start_incline": 1.0, "incline_step": 1.0, "max_incline": 15.0,
                 "step_s": 60, "mph_step": 0.3, "max_mph": 8.0, "cue_s": 3,
                 "strap_missing_s": 10, "timeout_s": 1200, "abort_mph": 2.0,
                 "a1_stay_s": 60, "a1_first": 0.75, "a1_second": 0.5}

SAFETY = "No handrails. Stop for chest pain or dizziness"
BANNER_S = 30


def settings(cfg):
    """The ramp numbers, clamped so nothing here can ask for more than the guards allow."""
    r = {**RAMP_DEFAULTS, **(cfg or {}).get("ramp", {})}
    r["max_mph"] = min(float(r["max_mph"]), CMD_MAX_MPH)
    r["max_incline"] = min(float(r["max_incline"]), MAX_INCLINE)
    r["ramp_mph"] = min(float(r["ramp_mph"]), r["max_mph"])
    r["pickup_mph"] = min(float(r["pickup_mph"]), r["max_mph"])
    r["warmup_mph"] = min(float(r["warmup_mph"]), r["max_mph"])
    return r


def stage_at(k, r):
    """(mph, incline) of ramp minute k (0 = the first minute after warm-up)."""
    k_top = int((r["max_incline"] - r["start_incline"]) / r["incline_step"] + 1e-9)   # the minute that first has max incline
    if k <= k_top:
        return r1(r["ramp_mph"]), round(min(r["max_incline"], r["start_incline"] + k * r["incline_step"]), 1)
    return r1(min(r["max_mph"], r["ramp_mph"] + r["mph_step"] * (k - k_top))), r["max_incline"]


def vo2(mph, incline):
    """ACSM running equation: 3.5 + 0.2 S + 0.9 S G (S in m/min, G a fraction). ml/kg/min."""
    s = mph * 26.8224
    return round(3.5 + 0.2 * s + 0.9 * s * incline / 100, 1)


def summarize(samples, a1_windows=None, stop_reason=None, step_s=60, hr_peak=None, a1_stay_s=60,
              a1_levels=(0.75, 0.5)):
    """The test's numbers from its samples. samples: [{"t": seconds into the ramp, "mph", "incline",
    "hr5": the strap's 5-s average heart rate or None}], about one a second. a1_windows: [{"t", "a1",
    "hr", "mph", "incline"}], usable windows of the ramp only, oldest first.
      stages        one per completed minute: minute (1 = first), mph, incline, hr (the newest 5-s
                    average heart rate in that minute, None if the strap gave none)
      max_hr        highest 5-s average strap heart rate (hr_peak: a higher one seen before a restart)
      vo2max_est    ACSM at the last completed minute (None before one completes)
      stop_reason   as given
      a1_below_075 / a1_below_050   {"hr", "mph", "incline", "minute"} where alpha1 first stays under
                    that level for a_stay_s (window times from first to last span that long), else None"""
    samples = [s for s in samples if s.get("t") is not None]
    stages = []
    if samples:
        t_last = samples[-1]["t"]
        n = 0
        while (n + 1) * step_s - 1 <= t_last:
            inn = [s for s in samples if n * step_s <= s["t"] < (n + 1) * step_s]
            if not inn:
                break
            hrs = [s["hr5"] for s in inn if s.get("hr5")]
            stages.append({"minute": n + 1, "mph": inn[-1]["mph"], "incline": inn[-1]["incline"],
                           "hr": round(hrs[-1]) if hrs else None})
            n += 1
    peaks = [s["hr5"] for s in samples if s.get("hr5")] + ([hr_peak] if hr_peak else [])
    out = {"max_hr": round(max(peaks), 1) if peaks else None,
           "vo2max_est": vo2(stages[-1]["mph"], stages[-1]["incline"]) if stages else None,
           "stages": stages, "stop_reason": stop_reason}
    if a1_windows is not None:
        for key, level in zip(("a1_below_075", "a1_below_050"), a1_levels):
            out[key] = _stays_below(a1_windows, level, a1_stay_s, step_s)
    return out


def _stays_below(wins, level, stay_s, step_s):
    """First run of consecutive windows all under `level` that spans stay_s; where the run began."""
    run = []
    for w in wins:
        if w.get("a1") is not None and w["a1"] < level:
            run.append(w)
            if w["t"] - run[0]["t"] >= stay_s:
                f = run[0]
                return {"hr": None if f.get("hr") is None else round(f["hr"], 1), "mph": f.get("mph"),
                        "incline": f.get("incline"), "minute": int(f["t"] // step_s) + 1}
        else:
            run = []
    return None


class RampCoach(EasyCoach):
    kind = "ramp"

    def __init__(self, cfg, now, state=None, threshold=None, guidance=False):
        super().__init__(cfg, now, threshold=threshold)
        self.r = settings(cfg)
        self.p = {**self.p, "warmup_mph": self.r["warmup_mph"]}   # _start_warmup's speed
        self.mode = "auto"
        self.stop_reason = None
        self.ended_in = None          # the phase the test ended in
        self.next_stage = 0           # the next ramp minute to cue
        self.picked_up = False        # the 6.0 pickup was cued
        self.samples = []             # one per second in the ramp
        self.a1_wins = []
        self.hr_peak = None
        self.no_hr_since = None
        self.gap = None
        self.failures = []

    # ---- numbers ---------------------------------------------------------------------------
    def target(self):
        return 0   # no heart-rate target: the heart is only recorded

    def aim(self):
        return 0, 0

    def ramp_s(self):
        return self.belt_s - self.r["warmup_s"]

    def stages(self):
        return summarize(self.samples, step_s=self.r["step_s"])["stages"]

    # ---- what the screen shows ----------------------------------------------------------
    def view(self, now):
        v = super().view(now)
        r = self.r
        top = r["warmup_s"] + r["timeout_s"]
        v.update(kind="ramp", target_hr=None, warm_end_hr=None, aim_lo=None, aim_hi=None, graph=[],
                 timeline=[("Warm-up", 0, r["warmup_s"]), ("Test", r["warmup_s"], top)], total_s=top,
                 stop_reason=self.stop_reason)
        if self.phase == "warmup":
            left = r["warmup_s"] - self.belt_s
            v["next"] = f"Max test\nHard part starts in {mmss(left)}"
        elif self.phase == "ramp":
            n = max(0, int(self.ramp_s() // r["step_s"]))
            mph, inc = stage_at(n, r)
            nmph, ninc = stage_at(n + 1, r)
            nxt = f"{ninc:g}%" if ninc != inc else f"{nmph:.1f} mph"
            v["next"] = (f"Minute {n + 1} · {mph:.1f} mph · {inc:g}%\n"
                         f"Next: {nxt} in {mmss((n + 1) * r['step_s'] - self.ramp_s())}")
        else:
            v["next"] = ("Max test over\nSit still 3 minutes, strap on" if self.stop_reason == "Belt stopped"
                         else f"Max test over: {self.stop_reason}\nPress STOP when you're done")
        return v

    SNAP = EasyCoach.SNAP + ("next_stage", "picked_up", "stop_reason", "ended_in", "hr_peak", "a1_wins")

    def snapshot(self, now):
        d = super().snapshot(now)
        d["kind"] = "ramp"
        d["samples"] = [[s["t"], s["mph"], s["incline"], s["hr5"]] for s in self.samples[::5]]
        return d

    def restore(self, d, now):
        """A restart (or reconnect) is a gap: the test is over and hands off. Only what was recorded
        comes back, for the carry-outs. Nothing is ever sent."""
        for k in ("next_stage", "picked_up", "stop_reason", "ended_in", "hr_peak", "a1_wins", "belt_s"):
            if k in d:
                setattr(self, k, d[k])
        self.samples = [{"t": t, "mph": m, "incline": i, "hr5": h} for t, m, i, h in d.get("samples") or []]
        self.ended_in = self.ended_in or d.get("phase")
        self.started, self.was_moving, self.last_t = True, False, now
        self._end("Listener restarted: test over, hands off")

    def stop(self, why):
        super().stop(why)
        self._end(why)

    def command(self, cmd, arg=None, now=0.0, mins=None, why=None):
        """No live commands change a max test; only "coach off" (let go) is allowed."""
        if (cmd or "").strip().lower() == "coach" and str(arg or "").strip().lower() == "off":
            return super().command(cmd, arg, now, mins, why)
        return self._cmd_log((cmd or "").strip().lower(), arg, False, "Max test: no commands during the test")

    LINK_MAX_FAILS = 3   # [G1] in a row: then the treadmill really isn't taking commands and the test ends

    def failed(self, why, now=None, act=None):
        """A command got no reply or was refused (the listener calls this). Ending the test on any single
        failure is too harsh, since one missed reply can still be obeyed by the belt. So: watch the belt
        for the command having worked anyway, carry on if it did, send the same command again if it didn't;
        LINK_MAX_FAILS in a row end the test as before. An ending's own commands still all get tried."""
        self.failures.append(why)
        self.cmd_failed = getattr(self, "cmd_failed", 0) + 1
        self.fail_n = getattr(self, "fail_n", 0) + 1
        if self.phase == "ended":
            return
        if self.fail_n >= self.LINK_MAX_FAILS or act is None or act[0] not in ("speed", "incline"):
            self._end(f"Treadmill refused a command ({why}): test over")
            self.mode = "done"
            return
        now = self.last_t if now is None else now
        bm, bi = self.belt
        ramp = abs(act[1] - (bm or 0)) * RAMP_S_PER_MPH if act[0] == "speed" else abs(act[1] - (bi or 0)) * RAMP_S_PER_PCT
        self.verify = (act[0], act[1], now + LINK_VERIFY_S + ramp)
        self.mode = "guidance"            # the listener sends nothing while the coach checks the belt
        self.link_log.append(f"command failed ({why}); {self.fail_n} in a row: checking the belt")

    def carry_out(self):
        """coach-state.json "ramp": the listener saves it when the workout ends. Personal data: it stays local (gitignored)."""
        out = summarize(self.samples, self.a1_wins, self.stop_reason, self.r["step_s"], self.hr_peak,
                        self.r["a1_stay_s"], (self.r["a1_first"], self.r["a1_second"]))
        out["ended_in"] = self.ended_in
        return out

    # ---- one tick --------------------------------------------------------------------------
    def tick(self, now, belt_mph, belt_inc, moving, hr15, a1, a1_ok, strap_gap, a1_hr=None, a1_t=None,
             a1_drift=None, hr_slope=None, hr5=None):
        dt = max(0.0, now - self.last_t)
        self.last_t = now
        if self.phase == "ended":
            self.mode = "done"       # the tick after an ending's commands went out: hands off for good
            return []
        self.belt = (belt_mph, belt_inc)
        r = self.r
        if not moving:               # a: STOP, the key, or a pause. Normal ending, nothing sent
            self._end("Belt stopped")
            return []
        if self.started and dt > GAP_S:
            return self._finish(f"Readings stopped for {dt:.0f} s: test over", self._abort(now, belt_mph)
                                if self.phase == "ramp" else [])
        self.was_moving = True
        self.belt_s += dt
        self.gap = strap_gap
        if hr15 is None or strap_gap is None:
            self.no_hr_since = self.no_hr_since if self.no_hr_since is not None else now
        else:
            self.no_hr_since = None
        if not self.started:
            self.started = True
            self.banner = (SAFETY, now + BANNER_S, "up")
            return self._start_warmup(now, belt_mph, belt_inc)
        if self.phase == "warmup" and self.belt_s >= r["warmup_s"]:
            self.phase = "ramp"
        ramp = self.phase == "ramp"
        if ramp:
            self._record(now, hr5 if hr5 is not None else hr15, a1, a1_ok, a1_hr, a1_t)

        # ---- a command went unanswered: did the belt do it anyway? if not, send it again ----
        if getattr(self, "verify", None):
            kind, value, until = self.verify
            got = belt_mph if kind == "speed" else belt_inc
            if got is not None and abs(got - value) <= (SPEED_TOL if kind == "speed" else INC_TOL):
                self.verify, self.mode, self.fail_n = None, "auto", 0
                self.cmd_late_ok = getattr(self, "cmd_late_ok", 0) + 1
                self.sent_at = now
                self.grace_until = max(self.grace_until, now + GRACE_S)
                self.link_log.append(f"{kind} {value:g} reached without a reply: test carries on")
            elif now >= until:
                self.verify, self.mode = None, "auto"
                self.cmd_retries = getattr(self, "cmd_retries", 0) + 1
                self.link_log.append(f"retrying {kind} {value:g} (try {self.cmd_retries})")
                return self._send(kind, value, now)
            else:
                return []                 # waiting on the belt: no cues, and its lag is not a takeover

        # ---- b: the runner changed the speed or incline (warm-up: cancelled, hands off) ----
        if self._taken(now, belt_mph, belt_inc):
            if ramp:
                return self._finish("You changed the speed or incline on the console: test over",
                                    self._send("incline", 0.0, now))
            return self._finish("You changed the speed or incline on the console: test cancelled", [])
        if ramp:
            # ---- e: hard timeout, c: strap missing ----
            if self.ramp_s() >= r["timeout_s"]:
                return self._finish(f"Time limit of {mmss(r['timeout_s'])} reached: test over", self._abort(now, belt_mph))
            if self._missing_s(now) > r["strap_missing_s"]:
                return self._finish(f"No heartbeat for over {r['strap_missing_s']} s: test over", self._abort(now, belt_mph))

        # ---- the countdown running, then the cues for the next step ----
        if self.pending:
            if now >= self.pending["due"]:
                out = self._send(self.pending["kind"], self.pending["value"], now)
                self.pending = None
                return out
            return []
        return self._cue(now, belt_mph)

    # ---- helpers -------------------------------------------------------------------------
    def _cue(self, now, belt_mph):
        r = self.r
        if not self.picked_up and self.belt_s >= r["warmup_s"] - r["pickup_s"] - r["cue_s"]:
            self.picked_up = True
            if self._missing_s(now) > r["strap_missing_s"]:   # no strap, no test: never go fast without a heartbeat
                return self._finish("No heartbeat from the strap: test cancelled before the fast part", [])
            mph = r1(r["pickup_mph"])
            self.last_reason = f"Pickup: {mph:.1f} mph for the last {r['pickup_s']} s"
            if mph <= (self.target_mph or 0) + 1e-9:
                return []
            self._schedule("speed", mph, now, f"Speed to {mph:.1f} mph")
            return [("beep", 2)]
        k = self.next_stage
        if self.belt_s < r["warmup_s"] + k * r["step_s"] - r["cue_s"]:
            return []
        mph, inc = stage_at(k, r)
        pmph, pinc = stage_at(k - 1, r) if k else (r1(r["pickup_mph"]), 0.0)
        self.next_stage += 1
        if inc > pinc + 1e-9:
            self._schedule("incline", inc, now, f"Incline to {inc:g}%")
            if mph > pmph + 1e-9:
                self.pending["then_speed"] = mph
        elif mph > pmph + 1e-9:
            self._schedule("speed", mph, now, f"Speed to {mph:.1f} mph")
        else:
            return []
        self.last_reason = f"Minute {k + 1}: {mph:.1f} mph, {inc:g}% incline"
        return [("beep", 2)]

    def _taken(self, now, belt_mph, belt_inc):
        """Same test as coach.py/hiit.py: the belt is off what we asked for by more than a key press
        (0.05 mph / 0.25 %), once it has had time to get there (GRACE_S + its ramp after each send)."""
        if self.pending:
            fm, fi = self.pending["from"]
            return (fm is not None and abs(belt_mph - fm) > SPEED_TOL) or (fi is not None and abs(belt_inc - fi) > INC_TOL)
        if now <= max(self.grace_until, self.sent_at + GRACE_S):
            return False
        return (self.target_mph is not None and abs(belt_mph - self.target_mph) > SPEED_TOL) or \
               (self.target_inc is not None and abs(belt_inc - self.target_inc) > INC_TOL)

    def _missing_s(self, now):
        m = self.gap or 0.0
        if self.no_hr_since is not None:
            m = max(m, now - self.no_hr_since)
        return m

    def _abort(self, now, belt_mph):
        """c/d/e: slow to abort_mph (never up: nothing may raise again) and incline 0."""
        out = []
        if belt_mph is None or belt_mph > self.r["abort_mph"] + SPEED_TOL:
            out += self._send("speed", r1(self.r["abort_mph"]), now)
        return out + self._send("incline", 0.0, now)

    def _end(self, reason):
        if self.phase != "ended":
            self.ended_in = self.ended_in or self.phase
            self.phase = "ended"
            self.stop_reason = reason
        self.pending = None
        self.mode = "done"
        self.last_reason = reason

    def _finish(self, reason, acts):
        """End the test now. With commands to send, the mode stays "auto" until the next tick so
        the listener carries them out; with none it is hands-off at once."""
        self._end(reason)
        if acts:
            self.mode = "auto"
            return acts + [("beep", 2)]
        return []

    def _record(self, now, hr5, a1, a1_ok, a1_hr, a1_t):
        rs = self.ramp_s()
        mph, inc = stage_at(max(0, int(rs // self.r["step_s"])), self.r)
        self.samples.append({"t": round(rs, 1), "mph": mph, "incline": inc, "hr5": hr5})
        if hr5 and (self.hr_peak is None or hr5 > self.hr_peak):
            self.hr_peak = hr5
        if a1_t is not None and a1_t != self.a1_seen:
            self.a1_seen = a1_t
            if a1_ok and a1 is not None and a1_hr is not None:
                self.a1_wins.append({"t": round(rs, 1), "a1": round(a1, 2), "hr": a1_hr, "mph": mph, "incline": inc})
