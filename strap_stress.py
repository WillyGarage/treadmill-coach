"""The heart strap's maths for the coach: no Bluetooth, no tkinter, no I/O, so all of it is
unit-tested (test_strap.py) and reused by strap.py.

Inputs are beats: (t, rr) with t the wall-clock second the beat was reported at and rr
the beat-to-beat interval in milliseconds.

What is computed, and the choices behind it:
- Artifacts (bad beats from a slipping strap or an extra/missed beat): an interval outside
  300-2000 ms, or more than 20% away from the median of its neighbours, is dropped. A
  window with more than 5% of its beats dropped is marked unreliable.
- DFA alpha1 (the Rogers/Gronwald method as Kubios computes it): 2-minute windows, box sizes 4-16
  beats. Before the DFA each window is repaired and detrended (see "DFA alpha1" below):
  odd beats (an early beat, a short interval and the long one after it) become average beats, and
  the slow heart-rate trend is taken out with smoothness priors (lambda 500). Without those, one
  early beat reads far too low for 2 minutes and a rising heart rate reads too high.
  The first time it drops below 0.75 (two windows running, from above) is marked as the
  aerobic threshold, approximately (0.75 is a commonly used marker, not a personal measurement).
"""
import bisect, math, statistics, struct

RR_MIN, RR_MAX = 300, 2000
NEIGHBOURS = 5          # beats each side for the local median
JUMP = 0.20             # more than 20% from the local median = artifact
UNRELIABLE_PCT = 5.0


# ---- parsing ---------------------------------------------------------------------
def parse_hr(data):
    """Heart Rate Measurement (0x2A37) -> (bpm, [rr ms]). RR comes in 1/1024 s."""
    d = bytes(data)
    f = d[0]
    if f & 1:
        hr, i = struct.unpack_from("<H", d, 1)[0], 3
    else:
        hr, i = d[1], 2
    if f & 8:
        i += 2  # energy expended
    rr = [round(struct.unpack_from("<H", d, j)[0] * 1000 / 1024) for j in range(i, len(d) - 1, 2)] if f & 16 else []
    return hr, rr


# ---- beats -----------------------------------------------------------------------

def clean(rr):
    """-> (list of kept-or-None per input beat, number dropped). Keeps positions so
    successive differences are only taken between truly adjacent good beats."""
    out = [r if r is not None and RR_MIN <= r <= RR_MAX else None for r in rr]
    keep = list(out)
    for i, r in enumerate(out):
        if r is None:
            continue
        nb = [x for x in out[max(0, i - NEIGHBOURS):i] + out[i + 1:i + 1 + NEIGHBOURS] if x is not None]
        if len(nb) >= 3:
            m = statistics.median(nb)
            if abs(r - m) > JUMP * m:
                keep[i] = None
    return keep, sum(1 for x in keep if x is None)

def _slope(xs, ys):
    mx, my = statistics.mean(xs), statistics.mean(ys)
    den = sum((x - mx) ** 2 for x in xs)
    return sum((x - mx) * (y - my) for x, y in zip(xs, ys)) / den if den else 0.0


# ---- DFA alpha1 (exercise) --------------------------------------------------------------
# Two faults in a plain DFA, both fixed here:
#  1. Trend. During exercise the beat-to-beat variation is only a millisecond or two, so any slow change
#     in heart rate dwarfs it, and DFA with linear boxes does not remove a trend in the intervals (only an
#     offset). A rising heart rate then reads as "easy" alpha1, a coach would speed up, and the heart
#     would rise further. The published method (Rogers/Gronwald, computed in Kubios) removes the trend
#     first with smoothness priors, lambda 500 (Tarvainen 2002): detrend() below.
#  2. Early beats. One premature beat (a short interval, then a long one that makes up for it) reads far
#     too low for the 2 minutes it stays in the window; the 20% artifact rule (clean) misses most of
#     them. mend_beats() below.
# What this does not fix: a rising heart rate at higher rates still reads somewhat higher after
# detrending. The coach takes that off each window and weights windows by how much the heart moved
# (coach.A1_RISE_BETA, A1_TREND_T0; dfa_at "trend").
EARLY_PCT = 0.03       # a beat this far from the local median can be an odd beat (during exercise, normal
                       # beats are under 1.5% off and early beats 3.4% and up, with nothing in between) ...
# Odd beats come in clusters (two pairs back to back next to a lost beat, a short-short-long triple, a pair a few
# percent short of two beats), so a rule that judges one short-long pair against its neighbours misses them: each
# pair's neighbourhood holds another. mend_beats() judges every beat against a robust local median and scatter,
# leaving odd beats out of the reference, and repeats.
MEND_NB_MED = 7         # beats each side for the local median a beat is judged against
MEND_NB_SCAT = 15       # beats each side for the local scatter (wider, so a cluster of odd beats can't inflate it)
MEND_K = 5.0            # odd when off the median by EARLY_PCT and by this many robust sd of the local scatter
MEND_MAX_RUN = 6        # longest run of odd beats mended as one
MEND_SUM_TOL = 0.04     # a run (with at most one neighbour) must add up to its own count of normal beats within this


def mend_beats(rr):
    """Odd beats in an exercise-sized series -> (same-length list, [(first, last) of each mended run]).

    A beat is odd when it is at least EARLY_PCT and MEND_K robust sd (1.4826 x the median distance over the
    MEND_NB_SCAT beats either side) away from the median of the MEND_NB_MED beats either side; odd beats are left
    out of every reference and the test repeated, so two early beats close together can't hide each other. A run of up
    to MEND_MAX_RUN odd beats, alone or with one neighbour, that adds up to its count of normal beats within
    MEND_SUM_TOL is replaced by that many equal beats (time kept: where the normal beats would have fallen). An odd
    run that does not add up becomes None (dropped, as clean() drops a lost beat). Longer runs are left as they are."""
    n = len(rr)
    gross = [r is None or r <= 0 for r in rr]     # (an early beat can be under clean()'s RR_MIN at a high heart rate)
    out = list(rr)
    if n < 8:
        return out, []

    def ref(i, skip):
        med = [rr[j] for j in range(max(0, i - MEND_NB_MED), min(n, i + MEND_NB_MED + 1)) if j != i and not skip[j]]
        if len(med) < 6:
            return None, None
        m = statistics.median(med)
        sc = [rr[j] for j in range(max(0, i - MEND_NB_SCAT), min(n, i + MEND_NB_SCAT + 1)) if j != i and not skip[j]]
        sm = statistics.median(sc)
        sd = 1.4826 * statistics.median(abs(x - sm) for x in sc)
        return m, max(EARLY_PCT * m, MEND_K * sd)

    odd = list(gross)
    for _ in range(3):
        nxt = list(gross)
        for i in range(n):
            if not gross[i]:
                m, thr = ref(i, odd)
                nxt[i] = m is not None and abs(rr[i] - m) >= thr
        if nxt == odd:
            break
        odd = nxt
    runs, used, i = [], [False] * n, 0
    while i < n:
        if not odd[i] or gross[i]:
            i += 1
            continue
        j = i
        while j + 1 < n and odd[j + 1] and not gross[j + 1]:
            j += 1
        if j - i + 1 > MEND_MAX_RUN:
            i = j + 1
            continue
        m, _thr = ref(i, odd)
        best = None
        for cands in (((i, j),), ((i - 1, j), (i, j + 1))):   # the run alone first; a neighbour only if it must
            for a, b in cands:
                if a < 0 or b >= n or b == a or any(gross[x] or used[x] for x in range(a, b + 1)) or m is None:
                    continue
                k = b - a + 1
                err = abs(sum(rr[a:b + 1]) - k * m) / (k * m)
                if err <= MEND_SUM_TOL and (best is None or err < best[0]):
                    best = (err, a, b)
            if best:
                break
        if best:
            _e, a, b = best
            v = sum(rr[a:b + 1]) / (b - a + 1)
            for x in range(a, b + 1):
                out[x], used[x] = v, True
            runs.append((a, b))
        else:
            for x in range(i, j + 1):
                out[x], used[x] = None, True
        i = j + 1
    return out, runs


def fix_early(rr):
    """Odd beats mended (mend_beats) -> (same-length list, [first index of each mended run that starts short]):
    the runs that look like an early beat (a short interval, then the pause that makes up for it). Runs that start
    long (a beat detected late) are mended too but not counted as early beats."""
    out, runs = mend_beats(rr)
    return out, [a for a, _b in runs if rr[a] < out[a]]


DETREND_LAMBDA = 500.0  # Kubios's smoothness-priors setting, defined on a 4 Hz series (cut-off 0.035 Hz)
DETREND_FS = 4.0


def smooth_trend(z, lam):
    """Smoothness-priors trend of a series (Tarvainen, Ranta-aho, Karjalainen 2002): the curve t that
    minimises |z - t|^2 + lam^2 |second differences of t|^2, i.e. (I + lam^2 D2'D2) t = z. That
    matrix has five diagonals, so it is solved exactly in one pass down and one back (LDL'), no
    numpy: 0.2 ms for a 2-minute window."""
    n = len(z)
    if n < 5:
        return [float(v) for v in z]
    mu = lam * lam
    d, l1, l2, y = [0.0] * n, [0.0] * n, [0.0] * n, [0.0] * n
    for i in range(n):
        di = 1.0 + mu * (1.0 if i in (0, n - 1) else 5.0 if i in (1, n - 2) else 6.0)
        b = -mu * (2.0 if i in (0, n - 2) else 4.0) if i < n - 1 else 0.0   # the entry one below the diagonal
        c = mu if i < n - 2 else 0.0                                        # two below
        yi = z[i]
        if i >= 1:
            di -= l1[i - 1] * l1[i - 1] * d[i - 1]
            b -= l2[i - 1] * l1[i - 1] * d[i - 1]
            yi -= l1[i - 1] * y[i - 1]
        if i >= 2:
            di -= l2[i - 2] * l2[i - 2] * d[i - 2]
            yi -= l2[i - 2] * y[i - 2]
        d[i], l1[i], l2[i], y[i] = di, b / di, c / di, yi
    t = [0.0] * n
    for i in range(n - 1, -1, -1):
        v = y[i] / d[i]
        if i + 1 < n:
            v -= l1[i] * t[i + 1]
        if i + 2 < n:
            v -= l2[i] * t[i + 2]
        t[i] = v
    return t


def detrend(rr):
    """The intervals minus their slow trend (heart rate drifting, speed changes), ready for DFA.
    Kubios quotes lambda 500 for a series resampled at 4 Hz (a cut-off of 0.035 Hz, about 28 s). The
    same cut-off on the beats themselves needs lambda x (beats per second / 4)^2, which agrees closely with resampling at 4 Hz."""
    if len(rr) < 5:
        return list(rr)
    rate = 1000.0 * len(rr) / sum(rr)
    trend = smooth_trend(rr, DETREND_LAMBDA * (rate / DETREND_FS) ** 2)
    return [r - t for r, t in zip(rr, trend)]


def dfa_alpha1(rr, nmin=4, nmax=16):
    """Detrended fluctuation analysis, short-term exponent, of an RR series (ms). The plain DFA: the
    caller repairs early beats and removes the slow trend first (dfa_at does)."""
    if len(rr) < nmax * 4:
        return None
    m = sum(rr) / len(rr)
    y, c = [], 0.0
    for r in rr:
        c += r - m
        y.append(c)
    xs, fs = [], []
    for n in range(nmin, nmax + 1):
        boxes = len(y) // n
        sq, cnt = 0.0, 0
        mi = (n - 1) / 2
        den = sum((i - mi) ** 2 for i in range(n))
        for b in range(boxes):
            seg = y[b * n:(b + 1) * n]
            ms = sum(seg) / n
            s = sum((i - mi) * (v - ms) for i, v in enumerate(seg)) / den
            for i, v in enumerate(seg):
                sq += (v - (ms + s * (i - mi))) ** 2
            cnt += n
        f = math.sqrt(sq / cnt) if cnt else 0
        if f > 0:
            xs.append(math.log(n))
            fs.append(math.log(f))
    return round(_slope(xs, fs), 3) if len(xs) > 3 else None


def dfa_windows(beats, window=120, step=20):
    """beats [(beat time, rr)] over a workout -> [{"t", "alpha1", "hr", "artifact_pct", "early", "drift"}],
    one per step, each over the preceding `window` seconds."""
    if not beats:
        return []
    out = []
    t, end = beats[0][0] + window, beats[-1][0]
    ts = [b[0] for b in beats]
    while t <= end + 0.001:
        out.append(dfa_at(beats, t, window, ts))
        t += step
    return out


def dfa_at(beats, t, window=120, ts=None):
    """One dfa_windows entry: the `window` seconds of beats ending at t. The live display
    calls this at the same times dfa_windows will, so live and post-workout numbers agree.
    Odd beats are mended (mend_beats), artifacts dropped (clean), the slow trend removed
    (detrend), then DFA. artifact_pct counts the dropped beats and every beat of every mended
    run; "early" is the number of mended runs. "drift" is how far the heart rate moved inside the window:
    the highest minus the lowest of its four quarter averages (30 s each), bpm, None if a quarter has
    no beats. alpha1 describes a steady state, so the coach only uses windows with a small drift."""
    ts = ts if ts is not None else [b[0] for b in beats]
    lo, hi = bisect.bisect_left(ts, t - window), bisect.bisect_right(ts, t)
    rr = [b[1] for b in beats[lo:hi]]
    fixed, runs = mend_beats(rr)
    kept, bad = clean(fixed)
    good = [x for x in kept if x is not None]
    a = dfa_alpha1(detrend(good)) if len(good) >= 64 else None
    mended = {i for a_, b_ in runs for i in range(a_, b_ + 1)}
    art = bad + sum(1 for i in mended if kept[i] is not None)
    q = [[], [], [], []]
    for (bt, _r), k in zip(beats[lo:hi], kept):
        if k is not None:
            q[min(3, max(0, int((bt - (t - window)) * 4 / window)))].append(k)
    drift = None
    if all(q):
        hrs = [60000 * len(x) / sum(x) for x in q]
        drift = round(max(hrs) - min(hrs), 1)
    # trend: the signed slope of the heart rate inside the window, bpm per minute (least squares over
    # the kept beats, instantaneous rate 60000/rr against beat time). Rising heart reads alpha1 high.
    trend = None
    pts = [(bt, 60000 / k) for (bt, _r), k in zip(beats[lo:hi], kept) if k]
    if len(pts) >= 20:
        mx = sum(p[0] for p in pts) / len(pts)
        my = sum(p[1] for p in pts) / len(pts)
        sxx = sum((p[0] - mx) ** 2 for p in pts)
        if sxx > 0:
            trend = round(60 * sum((p[0] - mx) * (p[1] - my) for p in pts) / sxx, 2)
    return {"t": round(t, 1), "alpha1": a, "hr": round(60000 / statistics.mean(good), 1) if good else None,
            "artifact_pct": round(100 * art / len(rr), 1) if rr else None, "early": len(runs), "drift": drift,
            "trend": trend}


def flagged(rr):
    """One bool per beat: True where the artifact filter drops it (a lost or false beat). The one
    per-beat rule: artifact_pct and lost_beats both count from it, so they cannot disagree."""
    return [k is None for k in clean(rr)[0]]


def artifact_pct(rr):
    """Share of these beats the artifact filter drops, percent (None without beats)."""
    if not rr:
        return None
    return round(100 * sum(flagged(rr)) / len(rr), 1)


def lost_beats(beats, now, gap=None, dropout_s=3):
    """beats [(beat time, rr)] up to `now` -> (lost_s, lost_60): seconds since the most recent flagged
    beat (None if none yet), and how many beats were flagged in the last 60 s. A gap with no beats at
    all of dropout_s or more counts as a loss right now (lost_s 0). The coach steers on a 15-s heart
    rate, which a lost beat contaminates for 15 s."""
    times = [b[0] for b, f in zip(beats, flagged([b[1] for b in beats])) if f]
    lost_s = round(max(0.0, now - times[-1]), 1) if times else None
    if gap is not None and gap >= dropout_s:
        lost_s = 0.0
    return lost_s, sum(1 for t in times if t >= now - 60)


def avg_hr(rr):
    """Mean heart rate (bpm) over these beats after the artifact filter, or None."""
    good = [x for x in clean(rr)[0] if x is not None] if rr else []
    return round(60000 / statistics.mean(good)) if good else None


def a1_colour(a1, cfg):
    """alpha1 band for the display: green / yellow / red against the config's cut-offs."""
    if a1 is None:
        return "grey"
    return "green" if a1 >= cfg["a1_easy_low"] else "yellow" if a1 >= cfg["a1_aet"] else "red"


class Pulse:
    """Heartbeat pulses for the display: one per RR interval, played back at the RR spacing,
    starting when the notification carrying them arrives (so about one notification behind
    the real beats). add() when RRs arrive; due(now) -> how many pulses fell due since last call."""

    def __init__(self, max_behind=3.0):
        self.max_behind = max_behind
        self.queue, self.next_t = [], 0.0

    def add(self, now, rrs):
        if self.next_t < now or self.next_t > now + self.max_behind:
            self.next_t = now  # a gap, or a backlog building up: restart from now
        for rr in rrs:
            self.queue.append(self.next_t)
            self.next_t += rr / 1000

    def due(self, now):
        n = 0
        while self.queue and self.queue[0] <= now:
            self.queue.pop(0)
            n += 1
        return n


def aerobic_threshold(windows, cut=0.75):
    """First crossing from above to below `cut`, held for two windows running. -> window or None."""
    ok = [w for w in windows if w["alpha1"] is not None and (w["artifact_pct"] or 0) <= UNRELIABLE_PCT]
    above = False
    for a, b in zip(ok, ok[1:]):
        if a["alpha1"] >= cut:
            above = True
        elif above and b["alpha1"] < cut:
            return a
    return None
