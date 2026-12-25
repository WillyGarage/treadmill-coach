"""A simulated walker for the easy-day coach (coach.py): python3 sim_coach.py [aet] [at4]

Used by test_coach.py's closed-loop tests and to tune the controller before anyone has to walk
on it. Every number below is a round, made-up example, not a measurement of any real person:
  - heart at steady state: at4 bpm at 4.0 mph flat, about 8 bpm per mph, +10 bpm at 15% incline
    per mph walked (climbing costs more the faster you go)
  - first-order lag, tau 90 s, plus slow drift of +0.4 bpm/min at a constant speed
  - strap noise: the 15-s heart rate jitters +-1.5 bpm
  - alpha1 for a 2-minute window = 0.75 at the aerobic threshold (aet), rising `a1_slope` (0.03)
    per bpm below it, from the window's mean heart rate (so it lags like the real one), plus
    wobble: AR(1), sd 0.2, 20-s autocorrelation 0.5, and a 1-2 minute dip to 0.3-0.6 around
    minute 4-6
Readings arrive every 20 s like strap.live_view's, with the window's heart-rate drift.
"""
import math
import random
import sys

from coach import EasyCoach


class Walker:
    def __init__(self, aet=130.0, at4=115.0, hr=85.0, tau=90.0, drift=0.4, seed=1,
                 a1_noise=0.2, a1_phi=0.5, hr_noise=1.5, a1_slope=0.03, dip=True):
        self.aet, self.at4, self.hr, self.tau, self.drift = aet, at4, hr, tau, drift
        self.rng = random.Random(seed)
        self.a1_noise, self.a1_phi, self.hr_noise, self.a1_slope, self.dip = a1_noise, a1_phi, hr_noise, a1_slope, dip
        self.wob = 0.0
        self.true = []            # true heart rate, one per second
        self.t = 0

    def steady(self, mph, inc):
        if mph <= 0:
            return 75.0
        return self.at4 + 8.0 * (mph - 4.0) + inc / 15 * 10 * mph + self.drift * self.t / 60

    def step(self, mph, inc):
        self.hr += (self.steady(mph, inc) - self.hr) / self.tau
        self.true.append(self.hr)
        self.t += 1

    def hr15(self):
        w = self.true[-15:]
        return round(sum(w) / len(w) + self.rng.uniform(-self.hr_noise, self.hr_noise))

    def slope(self):
        if len(self.true) < 60:
            return 0.0
        now = sum(self.true[-15:]) / 15
        then = sum(self.true[-60:-45]) / 15
        return (now - then) / 0.75 + self.rng.uniform(-2, 2)

    def window(self):
        """alpha1 over the last 2 minutes: (a1, mean hr, drift) or None before 2 minutes."""
        if len(self.true) < 120:
            return None
        w = self.true[-120:]
        h = sum(w) / 120
        self.wob = self.a1_phi * self.wob + self.rng.gauss(0, self.a1_noise * (1 - self.a1_phi ** 2) ** 0.5)
        dip = -0.6 if self.dip and 270 <= self.t < 360 else 0.0     # the minute-4-6 dip
        a1 = 0.75 + self.a1_slope * (self.aet - h) + self.wob + dip
        drift = abs(sum(w[-30:]) / 30 - sum(w[:30]) / 30)
        return max(0.2, min(1.8, a1)), h, drift


def walk(minutes=35, cfg=None, threshold=None, **body):
    """Coach drives the walker from GO (belt at 0.5 mph). -> (coach, trace of
    (t, hr15, mph, incline, target hr, a1 reading))."""
    from test_coach import CFG
    cfg = cfg or CFG
    b = Walker(**body)
    c = EasyCoach(cfg, 0.0, threshold=threshold)
    mph, inc, trace = 0.5, 0.0, []
    a1 = a1_t = a1_hr = drift = None
    for t in range(int(minutes * 60)):
        b.step(mph, inc)
        if t % 20 == 0 and b.window():
            a1, a1_hr, drift = b.window()
            a1_t = float(t)
        acts = c.tick(float(t), mph, inc, True, b.hr15(), a1, a1 is not None, 0.5, a1_hr, a1_t, drift, b.slope())
        for a in acts:
            if a[0] == "speed":
                mph = a[1]
            elif a[0] == "incline":
                inc = a[1]
        trace.append((t, b.hr15(), mph, inc, c.target() if c.phase in ("steady", "climb") else None, c.a1_med,
                      0.75 + b.a1_slope * (b.aet - sum(b.true[-120:]) / len(b.true[-120:]))))
        if c.mode == "done":
            break
    return c, trace


class HiitWalker(Walker):
    """For HIIT: above the aerobic threshold alpha1 keeps falling, more slowly, reaching 0.5 (the
    second threshold) about 15 bpm higher (vt2_above)."""

    def __init__(self, vt2_above=15.0, **kw):
        kw.setdefault("dip", False)
        super().__init__(**kw)
        self.vt2_above = vt2_above

    def true_a1(self, h):
        if h <= self.aet:
            return 0.75 + self.a1_slope * (self.aet - h)
        return 0.75 - 0.25 * (h - self.aet) / self.vt2_above

    def window(self):
        if len(self.true) < 120:
            return None
        w = self.true[-120:]
        h = sum(w) / 120
        self.wob = self.a1_phi * self.wob + self.rng.gauss(0, self.a1_noise * (1 - self.a1_phi ** 2) ** 0.5)
        drift = abs(sum(w[-30:]) / 30 - sum(w[:30]) / 30)
        return max(0.2, min(1.8, self.true_a1(h) + self.wob)), h, drift


def hiit_walk(minutes=60, cfg=None, state=None, threshold=130, **body):
    """HiitCoach drives a HiitWalker from GO; alpha1 windows every 5 s like strap.live_view.
    -> (coach, trace of (t, hr15, mph, phase, target))."""
    from test_coach import CFG
    from hiit import HiitCoach
    cfg = cfg or CFG
    body.setdefault("aet", 130.0)
    body.setdefault("at4", 120.0)
    b = HiitWalker(**body)
    c = HiitCoach(cfg, 0.0, state=state, threshold=threshold)
    mph, inc, trace = 0.5, 0.0, []
    a1 = a1_t = a1_hr = drift = None
    for t in range(int(minutes * 60)):
        b.step(mph, inc)
        if t % 5 == 0 and b.window():
            a1, a1_hr, drift = b.window()
            a1_t = float(t)
        acts = c.tick(float(t), mph, inc, True, b.hr15(), a1, a1 is not None, 0.5, a1_hr, a1_t, drift, b.slope())
        for a in acts:
            if a[0] == "speed":
                mph = a[1]
            elif a[0] == "incline":
                inc = a[1]
        trace.append((t, b.hr15(), mph, c.phase, c.target()))
        if c.phase == "cooldown" and c.belt_s - c.phase_at > c.h["cooldown_s"]:
            break
    return c, trace


def show_hiit(c):
    for r in c.rounds:
        print(f"interval {r['k']}: start {r['start_mph']:.1f} mph, target {r['target']}, heart in range after "
              f"{r['band_s'] if r['band_s'] is not None else '-'} s, end {r['end_mph']} mph, threshold heart "
              f"{r['vt2_hr'] or '-'}, recovery {mmss(r['recovery_s']) if r.get('recovery_s') else '-'}")
    print("ended early:", c.end_reason or "no", "| next time:", c.carry_out())


def ramp_walk(minutes=40, cfg=None, hr_max=180.0, strap_off_at=None, lower_at=None, tau=30.0):
    """RampCoach drives a runner whose heart follows the oxygen cost of the belt (first-order lag,
    tau 30 s; ramp.vo2) up to hr_max. The belt obeys at once. strap_off_at: second the strap goes quiet;
    lower_at: second the runner presses the speed down by 0.5 mph. -> (coach, sent, trace of (t, hr, mph, incline, phase))."""
    from test_coach import CFG
    from ramp import RampCoach, vo2
    c = RampCoach(cfg or CFG, 0.0)
    mph, inc, hr, sent, trace, hist = 0.5, 0.0, 80.0, [], [], []
    for t in range(int(minutes * 60)):
        hr += (min(hr_max, 70 + 2.0 * (vo2(mph, inc) - 8)) - hr) / tau
        hist.append(hr)
        if lower_at is not None and t == lower_at:
            mph = round(mph - 0.5, 1)
        off = strap_off_at is not None and t >= strap_off_at
        h = None if off else round(hr)
        gap = None if off else 0.5
        a1 = a1_hr = a1_t = None
        if t % 5 == 0 and len(hist) >= 60 and not off:
            a1_hr = sum(hist[-120:]) / len(hist[-120:])
            a1, a1_t = max(0.2, 1.3 - 0.0085 * (a1_hr - 100)), float(t)
        acts = c.tick(float(t), mph, inc, True, h, a1, a1 is not None, gap, a1_hr, a1_t, 2.0, 0.0, hr5=h)
        for a in acts:
            if a[0] in ("speed", "incline"):
                sent.append((t, *a))
                if a[0] == "speed":
                    mph = a[1]
                else:
                    inc = a[1]
        trace.append((t, h, mph, inc, c.phase))
        if c.mode == "done":
            break
    return c, sent, trace


def show_ramp(c, sent):
    out = c.carry_out()
    for g in out["stages"]:
        print(f"minute {g['minute']:2d}: {g['mph']:.1f} mph, {g['incline']:g}% incline, heart {g['hr']}")
    print("commands sent:", len(sent), "| last:", sent[-3:])
    print(f"stopped: {c.stop_reason} (in {c.ended_in}) | max heart {out['max_hr']} | estimated VO2max {out['vo2max_est']}")
    print("alpha1 under 0.75 for a minute:", out["a1_below_075"], "| under 0.5:", out["a1_below_050"])


def mmss(s):
    return f"{int(s) // 60}:{int(s) % 60:02d}"


def show(trace, every=60):
    for t, hr, mph, inc, tgt, a1, true in trace[::every]:
        print(f"{t // 60:2d}:{t % 60:02d}  heart {hr:3d}  target {tgt if tgt else '-':>3}  "
              f"speed {mph:.1f}  incline {inc:g}  alpha1 seen {a1 if a1 is not None else '-'}  true {true:.2f}")


def in_band(c, trace):
    """Share of seconds, from minute 5 on and skipping 3 minutes after the climb starts, that the
    walker's true alpha1 sits in 0.85-1.0."""
    climb = (c.warm_end_s or 300) + c.p["steady_s"]
    w = [x[6] for x in trace if x[0] >= 300 and not climb <= x[0] < climb + 180]
    return sum(0.85 <= a <= 1.0 for a in w) / max(1, len(w))


def too_hard(c, trace):
    climb = (c.warm_end_s or 300) + c.p["steady_s"]
    w = [x[6] for x in trace if x[0] >= 300 and not climb <= x[0] < climb + 180]
    return sum(a < 0.75 for a in w) / max(1, len(w))


if __name__ == "__main__":
    if sys.argv[1:2] == ["hiit"]:
        c, tr = hiit_walk()
        show_hiit(c)
        sys.exit(0)
    if sys.argv[1:2] == ["ramp"]:
        c, sent, tr = ramp_walk()
        show_ramp(c, sent)
        sys.exit(0)
    aet = float(sys.argv[1]) if len(sys.argv) > 1 else 130
    at4 = float(sys.argv[2]) if len(sys.argv) > 2 else 115
    c, tr = walk(aet=aet, at4=at4)
    show(tr)
    print("speed changes:", c.changes)
    print("true alpha1 in 0.85-1.0 after minute 5: %.0f%%" % (100 * in_band(c, tr)))


class ClimbBody:
    """A made-up heart for testing an incline switch, at 1 Hz from speed and incline: steady state
    65 + 15 x mph flat and 55 + 25 x mph at 15% (linear in between), drift +0.5 bpm per minute, lag
    tau 45 s (short on purpose: the transient right after a switch is what matters). With a climb/flat
    speed ratio that is too low the heart dips after the switch and the coach chases it; at the right
    ratio (here about 0.75 at the speeds used in the tests) it doesn't."""

    def __init__(self, hr=133.0, t0_min=20.0, seed=1, noise=1.0, tau=45.0):
        import random
        self.hr, self.t, self.t0, self.tau = hr, 0, t0_min * 60, tau
        self.rng, self.noise, self.true = random.Random(seed), noise, []

    def steady(self, mph, inc):
        k = max(0.0, min(1.0, inc / 15.0))
        base = (65.0 + 15.0 * mph) * (1 - k) + (55.0 + 25.0 * mph) * k
        return base + 0.5 * (self.t0 + self.t) / 60

    def step(self, mph, inc):
        self.hr += (self.steady(mph, inc) - self.hr) / self.tau
        self.true.append(self.hr)
        self.t += 1

    def hr15(self):
        w = self.true[-15:]
        return round(sum(w) / len(w) + self.rng.uniform(-self.noise, self.noise))


def transition(c, body, mph, inc, seconds, start_t):
    """Drive coach c with body from start_t for seconds; the belt obeys at once. -> (trace, mph, inc):
    trace [(t, heart, mph, incline, phase)]."""
    trace = []
    for i in range(seconds):
        t = float(start_t + i)
        body.step(mph, inc)
        for a in c.tick(t, mph, inc, True, body.hr15(), None, False, 0.5, None, None, None, 0.0):
            if a[0] == "speed":
                mph = a[1]
            elif a[0] == "incline":
                inc = a[1]
        trace.append((t, body.true[-1], mph, inc, c.phase))
    return trace, mph, inc


def switch_score(trace, t_switch, window=240):
    """Heart peak-to-trough and speed reversals in the `window` s after a switch (scorecard F)."""
    w = [r for r in trace if t_switch <= r[0] < t_switch + window]
    hearts = [r[1] for r in w]
    sp = [r[2] for r in w]
    rev, last = 0, 0
    for a, b in zip(sp, sp[1:]):
        if abs(b - a) >= 0.05:
            d = 1 if b > a else -1
            if last and d != last:
                rev += 1
            last = d
    return max(hearts) - min(hearts), rev


# ---- ExampleRunner: the closed-loop simulated runner ------------------------------------------------------------
# Every number below is a round, made-up example (not fitted to anyone): enough structure to exercise the coach
# (asymmetric heart lags, a day offset, the 0.85 point, an early dip, correlated reading noise) without
# describing a real body. Replace them with your own fitted values if you want the scorecard to mean something
# for you; pass `params=` to ExampleRunner or edit SIM_DEFAULTS.
SIM_DEFAULTS = {
    # heart: steady state = day offset + b0 x mph + c15 x mph x k + d15 x k + drift x moving minutes (k = incline/15)
    "b0": 15.0, "c15": 10.0, "d15": -10.0, "drift": 0.5,
    "tau_up": 60.0, "tau_down": 180.0,            # rises in ~1 min, falls ~3x slower
    "tau_up_early": 0.0, "tau_down_early": 0.0,   # a different lag early in the workout (0 = same as later)
    "early_from_min": 3.0, "fall_switch_min": 13.0,  # the window those early lags apply to
    "fast_share": 0.0, "tau_fast": 30.0,          # share of the response through a fast symmetric lag instead
    "dead_s": 0,                                  # seconds before the heart starts answering the belt
    "dead_early_s": 0,                            # ... in the early window only
    "tau_up_late": 0, "tau_down_late": 0, "dead_late_s": 0,   # after the early window; 0 = the whole-workout value
    "deck_s_per_pct": 0.0,                        # the deck's travel: the treadmill reports a new incline at once, the
                                                  # deck gets there at 1/this % a second (0 = at once)
    "off_mean": 65.0, "off_sd": 5.0,              # day offset (bpm)
    "w_fast_sd": 1.0, "w_fast_tau": 20.0,         # the heart's own wander around the steady state
    "w_slow_sd": 0.0, "w_slow_tau": 200.0,        # (a slower wander: off)
    # alpha1: logistic in (window heart - the 0.85 point), slope s_loc at 0.85, between lo and hi
    "s_loc": 0.02, "lo": 0.20, "hi": 1.45,
    "hr85_mean": 130.0, "hr85_sd": 2.0,           # the day's 0.85 point
    "link_a": 0.0, "link_b": 0.0, "link_sd": 0.0,  # ... or link_a + link_b x the day offset, leftover sd
    "start_err_sd": 0.0,                          # how far the start rule misses the day's point (sd, bpm)
    "early_mean": 10.0, "early_sd": 2.0,          # 0.85 point this much lower until belt minute early_full_min, gone by early_end_min
    "early_full_min": 5.0, "early_end_min": 15.0,
    "wander_sd": 0.5, "wander_tau": 600.0,        # slow wander of the 0.85 point inside a workout (bpm, s)
    "noise_med": 0.15, "noise_logsd": 0.2,        # per-day sd of a reading around the curve (lognormal)
    "noise_white": 0.15, "noise_ma_s": 120.0,     # share that is per-window jitter; the rest is the 2-min window's
    "noise_lobe": 0.15,                           # the shared part minus this x itself 2 min earlier
}


def sim_params():
    """ExampleRunner's numbers: a copy of SIM_DEFAULTS."""
    return dict(SIM_DEFAULTS)


class ExampleRunner:
    """A made-up runner for the closed-loop scorecard (see SIM_DEFAULTS; no real person's numbers).
      heart   rises with a 60-s lag and falls with a 180-s one; steady state 15 bpm per mph flat, 25 at 15%;
              +0.5 bpm a minute of drift; the strap heart wanders 1 bpm (sd) with ~20-s memory.
      alpha1  0.85 - 0.02 per bpm over the day's 0.85 point (logistic, flat beyond 0.20 and 1.45); the point
              is about 10 bpm lower until belt minute 5 and back by 15, wanders ~0.5 bpm inside a workout;
              reading noise with a per-day size, mostly shared by the overlapping 2-min windows and partly
              per-window jitter; the rising-heart bias (coach.A1_RISE_*).
    day: dict to pin the day (off, hr85, early, noise); otherwise each is drawn from the spread above with `seed`."""

    def __init__(self, seed=1, hr0=95.0, day=None, params=None, rise=True, rise_scale=1.0):
        import random
        P = dict(params or sim_params())
        self.P = P
        drng = random.Random(7000 + seed)
        off = drng.gauss(P["off_mean"], P["off_sd"])
        # the day's 0.85 point can move with the day's heart level (link_b); 0 = drawn alone
        hr85 = (drng.gauss(P["link_a"] + P["link_b"] * off, P["link_sd"]) if P.get("link_b")
                else drng.gauss(P["hr85_mean"], P["hr85_sd"]))
        d = {"off": off, "hr85": hr85,
             "early": max(0.0, drng.gauss(P["early_mean"], P["early_sd"])),
             "noise": P["noise_med"] * math.exp(drng.gauss(0.0, P["noise_logsd"]))}
        d.update(day or {})
        self.day = d
        self.hr85 = d["hr85"]
        self.rng = random.Random(seed)
        self.hr, self.t, self.moving_s = hr0, 0, 0
        self.xa = self.xf = hr0          # the slow (asymmetric) and fast (symmetric) parts of the heart's answer
        self.belt_hist = []
        self.rise, self.rise_scale = rise, rise_scale
        self.wf = self.ws = self.wa = 0.0
        self.true, self.meas, self.white, self.jit = [], [], [], []
        self.ma_k = max(1, int(round(P["noise_ma_s"] / 5)))
        self._ma = 0.0
        self.ma_hist = []

    def steady(self, mph, inc):
        P = self.P
        if mph <= 0.6:
            return 75.0
        k = max(0.0, min(1.0, inc / 15.0))
        return self.day["off"] + P["b0"] * mph + P["c15"] * mph * k + P["d15"] * k + P["drift"] * self.moving_s / 60

    def step(self, mph, inc=0.0):
        P, g = self.P, self.rng.gauss
        self.moving_s += mph > 0.6
        d = int(P.get("dead_s", 0) or 0)
        m = self.moving_s / 60
        if P.get("dead_early_s") and P.get("early_from_min", 3.0) <= m <= P.get("fall_switch_min", 10.0):
            d = int(P["dead_early_s"])
        elif P.get("dead_late_s") and m > P.get("fall_switch_min", 10.0):
            d = int(P["dead_late_s"])
        dk = P.get("deck_s_per_pct", 0.0) or 0.0
        if dk <= 0 or not hasattr(self, "deck"):
            self.deck = inc
        else:
            self.deck = inc if abs(inc - self.deck) <= 1.0 / dk else self.deck + (1.0 / dk) * (1 if inc > self.deck else -1)
        self.belt_hist.append((mph, self.deck))
        if len(self.belt_hist) > 30:
            self.belt_hist.pop(0)
        ss = self.steady(*self.belt_hist[max(0, len(self.belt_hist) - 1 - d)])
        self.xa += (ss - self.xa) / (self.lag("tau_up") if ss > self.xa else self.lag("tau_down"))
        self.xf += (ss - self.xf) / P.get("tau_fast", 30.0)
        f = P.get("fast_share", 0.0) or 0.0
        self.hr = (1 - f) * self.xa + f * self.xf
        for name, sd, tau in (("wf", P["w_fast_sd"], P["w_fast_tau"]), ("ws", P["w_slow_sd"], P["w_slow_tau"]),
                              ("wa", P["wander_sd"], P["wander_tau"])):
            phi = 1 - 1 / tau
            setattr(self, name, phi * getattr(self, name) + g(0, sd * (1 - phi ** 2) ** 0.5))
        self.t += 1
        self.true.append(self.hr)
        self.meas.append(self.hr + self.wf + self.ws)
        if self.t % 5 == 0:                    # one white draw per 5-s window: the 2-min window's share and the jitter
            self.white.append(g(0, 1))
            self.jit.append(g(0, 1))
            k = self.ma_k
            self._ma += self.white[-1] - (self.white[-k - 1] if len(self.white) > k else 0.0)
            self.ma_hist.append(self._ma / k ** 0.5)

    def hr15(self):
        w = self.meas[-15:]
        return round(sum(w) / len(w)) if w else None

    def lag(self, which):
        """The heart's rise or fall lag now: the *_early value in the first fall_switch_min moving minutes (early in a
        workout the heart can answer the belt faster), blending to the later one over the next 5 minutes."""
        P = self.P
        late, e = P.get(which + "_late") or P[which], P.get(which + "_early", 0) or 0
        if not e:
            return late
        m, sw = self.moving_s / 60, P.get("fall_switch_min", 10.0)
        if m < P.get("early_from_min", 3.0):
            return late
        if m <= sw:
            return e
        return late if m >= sw + 5 else e + (late - e) * (m - sw) / 5

    def point85(self):
        """The 0.85 point now: the day's level, minus the early dip, plus the slow wander."""
        P, m = self.P, self.moving_s / 60
        e = 0.0
        if m < P["early_end_min"]:
            e = self.day["early"] * min(1.0, (P["early_end_min"] - m) / (P["early_end_min"] - P["early_full_min"]))
        sh = getattr(self, "shift", None)   # (moving minute, bpm, ramp minutes): a mid-workout move of the point
        if sh and m > sh[0]:
            e -= sh[1] * min(1.0, (m - sh[0]) / sh[2])
        return self.day["hr85"] - e + self.wa

    def curve(self, dh):
        P = self.P
        lo, hi, s = P["lo"], P["hi"], P["s_loc"]
        f0 = (0.85 - lo) / (hi - lo)
        k = s / ((hi - lo) * f0 * (1 - f0))
        x = k * dh + math.log(1 / f0 - 1)
        return lo + (hi - lo) / (1 + math.exp(max(-50.0, min(50.0, x))))

    def window(self):
        """-> dict like strap_stress.dfa_at for the last 120 s (None before 60 s of data)."""
        if len(self.meas) < 60 or not self.white:
            return None
        h = self.meas[-120:]
        n = len(h)
        hrw = sum(h) / n
        mx = (n - 1) / 2
        trend = 60 * sum((i - mx) * (v - hrw) for i, v in enumerate(h)) / sum((i - mx) ** 2 for i in range(n))
        q = [h[i * n // 4:(i + 1) * n // 4] for i in range(4)]
        qm = [sum(x) / len(x) for x in q]
        a1 = self.curve(hrw - self.point85())
        if self.rise and trend > 0:
            import coach
            lo, hi = coach.A1_RISE_HR
            a1 += self.rise_scale * coach.A1_RISE_BETA * min(trend, coach.A1_RISE_CAP) * max(0.0, min(1.0, (hrw - lo) / (hi - lo)))
        P, c, k = self.P, self.P["noise_lobe"], self.ma_k
        shared = self.ma_hist[-1] - c * (self.ma_hist[-1 - k] if len(self.ma_hist) > k else 0.0)
        a1 += self.day["noise"] * ((1 - P["noise_white"]) ** 0.5 * shared / (1 + c * c) ** 0.5 + P["noise_white"] ** 0.5 * self.jit[-1])
        return {"t": float(self.t), "alpha1": round(max(0.05, a1), 3), "hr": round(hrw, 1), "artifact_pct": 0.0,
                "drift": round(max(qm) - min(qm), 1), "trend": round(trend, 2)}
