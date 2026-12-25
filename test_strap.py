"""Offline tests for the heart strap: maths (strap_stress) and the live view (strap.live_view)
with synthetic beats. Run:  python3 -m unittest test_strap -v
No Bluetooth, no tkinter."""
import math, random, time, unittest

import strap_stress as S

def rsa_beats(minutes=5, hr=62, amp_bpm=8, breath_hz=0.1, t0=1_000_000.0, noise=0.0, seed=1):
    """Synthetic beats with heart rate swinging at the breathing rate."""
    rnd = random.Random(seed)
    out, t = [], t0
    while t < t0 + minutes * 60:
        h = hr + amp_bpm / 2 * math.sin(2 * math.pi * breath_hz * (t - t0)) + rnd.gauss(0, noise)
        rr = 60000 / h
        t += rr / 1000
        out.append((t, round(rr)))
    return out


def white_rr(n, mean=600, sd=25, seed=2):
    rnd = random.Random(seed)
    return [mean + rnd.gauss(0, sd) for _ in range(n)]


def brown_rr(n, mean=900, seed=3):
    rnd = random.Random(seed)
    x, out = 0.0, []
    for _ in range(n):
        x = 0.97 * x + rnd.gauss(0, 12)
        out.append(mean + x)
    return out


class Parsing(unittest.TestCase):
    def test_hr_with_rr(self):
        # flags 0x10: 8-bit HR + RR; HR 62, RR 1000/1024 s units
        hr, rr = S.parse_hr(bytes([0x10, 62]) + (1000).to_bytes(2, "little") + (980).to_bytes(2, "little"))
        self.assertEqual(hr, 62)
        self.assertEqual(rr, [977, 957])

    def test_hr_16bit_no_rr(self):
        self.assertEqual(S.parse_hr(bytes([0x01, 0x2C, 0x01])), (300, []))


class Artifacts(unittest.TestCase):
    def test_out_of_range_and_jumps(self):
        rr = [900, 910, 905, 1810, 900, 250, 895, 905, 910, 2500, 900]
        kept, bad = S.clean(rr)
        self.assertEqual(bad, 3)
        self.assertIsNone(kept[3])
        self.assertIsNone(kept[5])
        self.assertIsNone(kept[9])


class Dfa(unittest.TestCase):
    def test_white_noise_below_threshold(self):
        a = S.dfa_alpha1(white_rr(240))
        self.assertLess(a, 0.75)
        self.assertGreater(a, 0.3)

    def test_correlated_above(self):
        self.assertGreater(S.dfa_alpha1(brown_rr(240)), 1.0)

    def test_threshold_crossing(self):
        rr = brown_rr(600) + white_rr(600, mean=500)
        t, beats = 0.0, []
        for r in rr:
            t += r / 1000
            beats.append((t, r))
        w = S.dfa_windows(beats)
        cross = S.aerobic_threshold(w)
        self.assertIsNotNone(cross)
        self.assertGreater(cross["t"], 500)   # the correlated part lasts ~9 minutes
        self.assertLess(cross["t"], 900)

    def test_never_above_no_crossing(self):
        t, beats = 0.0, []
        for r in white_rr(800, mean=500):
            t += r / 1000
            beats.append((t, r))
        self.assertIsNone(S.aerobic_threshold(S.dfa_windows(beats)))



def exercise_rr(n=300, mean=450.0, sd=0.6, rise_bpm=0.0, seed=5):
    """Beats during exercise, as the strap reports them: whole ms, a small white variation, and the heart
    rate rising rise_bpm evenly across the series."""
    rng = random.Random(seed)
    hr0 = 60000 / mean
    return [int(round(60000 / (hr0 - rise_bpm / 2 + rise_bpm * i / (n - 1)) + rng.gauss(0, sd))) for i in range(n)]


def timed(rr, t0=1000.0):
    t, out = t0, []
    for r in rr:
        t += r / 1000
        out.append((t, r))
    return out


def plain_dfa_window(rr):
    """alpha1 as a plain calculation would give it: the 20% artifact rule, then DFA, nothing else."""
    return S.dfa_alpha1([x for x in S.clean(rr)[0] if x is not None])


class DfaRepaired(unittest.TestCase):
    """Two faults in a plain alpha1 calculation: a moving heart rate reads high, one early beat reads low."""

    def test_trend_is_solved_exactly(self):
        z = [float(v) for v in exercise_rr(12, sd=3.0, seed=9)]
        lam, n = 7.0, 12
        # the same equations solved the long way: (I + lam^2 D2'D2) t = z by Gaussian elimination
        A = [[0.0] * n for _ in range(n)]
        for i in range(n):
            A[i][i] = 1.0
        for r in range(n - 2):
            for a, ca in ((r, 1), (r + 1, -2), (r + 2, 1)):
                for b, cb in ((r, 1), (r + 1, -2), (r + 2, 1)):
                    A[a][b] += lam * lam * ca * cb
        M = [row[:] + [z[i]] for i, row in enumerate(A)]
        for i in range(n):
            for j in range(i + 1, n):
                f = M[j][i] / M[i][i]
                M[j] = [x - f * y for x, y in zip(M[j], M[i])]
        want = [0.0] * n
        for i in range(n - 1, -1, -1):
            want[i] = (M[i][n] - sum(M[i][j] * want[j] for j in range(i + 1, n))) / M[i][i]
        got = S.smooth_trend(z, lam)
        self.assertLess(max(abs(a - b) for a, b in zip(got, want)), 1e-8)

    def test_a_straight_line_is_all_trend(self):
        line = [500.0 - 0.1 * i for i in range(300)]
        self.assertLess(max(abs(v) for v in S.detrend(line)), 1e-6)

    def test_rising_heart_rate_no_longer_reads_easy(self):
        """The fault: the same beats read 0.2-0.5 higher when the heart rate rises 9 bpm across the
        window. One window's alpha1 wobbles by +-0.06 whatever is done, so the repair is judged on 12."""
        was, now = [], []
        for seed in range(5, 17):
            flat, rising = exercise_rr(seed=seed), exercise_rr(seed=seed, rise_bpm=9.0)
            was.append(S.dfa_alpha1(rising) - S.dfa_alpha1(flat))
            now.append(S.dfa_alpha1(S.detrend(rising)) - S.dfa_alpha1(S.detrend(flat)))
            self.assertLess(S.dfa_alpha1(S.detrend(rising)), 0.75)        # random beats stay "hard", rising or not
        self.assertGreaterEqual(min(was), 0.2)                            # as it was: every one read easier
        self.assertGreater(sum(was) / len(was), 0.3)
        self.assertLess(abs(sum(now) / len(now)), 0.04)                   # repaired: no lean either way
        self.assertLess(max(abs(v) for v in now), 0.2)

    def test_detrending_keeps_what_alpha1_measures(self):
        self.assertLess(S.dfa_alpha1(S.detrend(white_rr(300))), 0.75)
        self.assertGreater(S.dfa_alpha1(S.detrend(brown_rr(300))), 1.0)

    def test_early_beat_found_and_repaired(self):
        rr = [450, 451, 452, 450, 450, 451, 450, 450, 390, 510, 456, 452, 451, 450, 452, 451, 451]   # one early beat
        fixed, pairs = S.fix_early(rr)
        self.assertEqual(pairs, [8])
        self.assertEqual(fixed[8:10], [450.0, 450.0])
        self.assertEqual(sum(fixed), sum(rr))                 # no time added or lost
        self.assertEqual(S.flagged(rr), [False] * len(rr))    # the 20% rule never saw it

    def test_small_and_large_early_beats(self):
        base = [410, 411, 410, 409, 410, 411, 410, 410]
        self.assertEqual(S.fix_early(base + [402, 430] + base)[1], [8])     # 3.4% each way
        self.assertEqual(S.fix_early(base + [260, 572] + base)[1], [8])     # 37% each way

    def test_ordinary_beats_are_not_early_beats(self):
        self.assertEqual(S.fix_early(exercise_rr(300, sd=2.0))[1], [])
        rng = random.Random(4)                                              # resting-size variation, fully random:
        self.assertLess(len(S.fix_early([int(rng.gauss(600, 25)) for _ in range(10000)])[1]), 5)   # rare, not never
        beats = [r for _t, r in rsa_beats(minutes=3)]                       # deep slow breathing, heart swinging a few bpm
        self.assertEqual(S.fix_early([int(r) for r in beats])[1], [])
        base = [450] * 8
        self.assertEqual(S.fix_early(base + [390, 600] + base)[1], [])      # does not add up to two beats: strap noise
        self.assertEqual(S.fix_early(base + [510, 390] + base)[1], [])      # long then short is not an early beat


    def test_clustered_odd_beats(self):
        """Odd beats come in clusters: two odd pairs back to back beside a lost beat, a short-short-long
        triple, a pair a few percent short of two beats. A rule that judges one pair at a time mends none
        of them and alpha1 reads far too low for two minutes. The beats here are synthetic: a smooth
        slow drift around 510 ms with a little jitter, and the clusters put in by hand."""
        rng = random.Random(12)
        rr = [int(round(510 - 0.02 * i + rng.gauss(0, 1.5))) for i in range(240)]
        for i, v in ((30, 480), (31, 540), (32, 478), (33, 542)):                  # two odd pairs back to back
            rr[i] = v
        rr[60] = 1010                                                             # a lost beat
        rr[90], rr[91], rr[92] = 430, 580, 520                                    # short, long, a touch long
        rr[120], rr[121] = 490, 530                                               # a pair that adds up to two beats
        rr[150], rr[151], rr[152] = 350, 330, 840                                 # short-short-long: three beats in one
        rr[200] = 1005                                                            # another lost beat
        fixed, runs = S.mend_beats(rr)
        self.assertGreaterEqual(len(runs), 4)
        self.assertEqual([rr[i] for i, x in enumerate(fixed) if x is None], [1010, 1005])   # lost beats: dropped
        t, beats = 0.0, []
        for r_ in rr:
            t += r_ / 1000
            beats.append((t, r_))
        w = S.dfa_at(beats, t, 120)
        self.assertGreater(w["alpha1"], 0.3)
        self.assertEqual(w["early"], len(runs))

    def test_one_early_beat_no_longer_wrecks_the_window(self):
        rr = exercise_rr(300, sd=1.5, seed=8)
        hit = list(rr)
        hit[150], hit[151] = hit[150] - 62, hit[151] + 59
        clean_w, hit_w = S.dfa_at(timed(rr), 1e9, window=1e9), S.dfa_at(timed(hit), 1e9, window=1e9)
        self.assertGreater(abs(plain_dfa_window(hit) - plain_dfa_window(rr)), 0.15)   # as it was
        self.assertLess(abs(hit_w["alpha1"] - clean_w["alpha1"]), 0.05)               # repaired
        self.assertEqual((clean_w["early"], hit_w["early"]), (0, 1))
        self.assertEqual(hit_w["artifact_pct"], round(100 * 2 / 300, 1))              # both beats count as artifacts
        self.assertEqual(hit_w["hr"], clean_w["hr"])

    def test_drift_sees_a_rise_and_fall_inside_the_window(self):
        steady = timed([400] * 300)
        self.assertEqual(S.dfa_at(steady, steady[-1][0], window=120)["drift"], 0.0)
        hump = timed([420] * 75 + [400] * 150 + [420] * 75)     # 143 -> 150 -> 143 bpm: first and last 30 s agree
        self.assertGreater(S.dfa_at(hump, hump[-1][0], window=120)["drift"], 5)
        self.assertIsNone(S.dfa_at(steady[:20], steady[19][0], window=120)["drift"])   # a quarter with no beats

    def test_fast_enough_for_every_5_seconds(self):
        b = timed(exercise_rr(320, sd=1.0, rise_bpm=6.0))
        t0 = time.perf_counter()
        for _ in range(5):
            S.dfa_at(b, b[-1][0], window=120)
        self.assertLess((time.perf_counter() - t0) / 5, 0.05)



class LiveDisplay(unittest.TestCase):
    """The treadmill's live screen (coaching spec step 1)."""

    def beats(self):
        rr = brown_rr(400) + white_rr(400, mean=500)
        t, out = 1000.0, []
        for r in rr:
            t += r / 1000
            out.append((t, r))
        return out

    def test_live_alpha1_matches_post_workout(self):
        """Live windows are computed at the same times as dfa_windows, on the trailing beats only."""
        b = self.beats()
        post = S.dfa_windows(b)
        first = b[0][0]
        for w in post[::5]:
            tail = [x for x in b if x[0] <= w["t"]][-700:]
            self.assertEqual(S.dfa_at(tail, w["t"]), w)
        self.assertEqual(post[0]["t"], round(first + 120, 1))

    def test_pulse_plays_beats_at_rr_spacing(self):
        p = S.Pulse()
        p.add(10.0, [800, 800])
        self.assertEqual(p.due(10.0), 1)
        self.assertEqual(p.due(10.5), 0)
        self.assertEqual(p.due(10.81), 1)
        p.add(11.0, [800])        # carries on from where the last one left off
        self.assertEqual(p.due(11.59), 0)
        self.assertEqual(p.due(11.61), 1)

    def test_pulse_restarts_after_gap_and_backlog(self):
        p = S.Pulse()
        p.add(10.0, [1000])
        p.add(30.0, [1000])       # 20 s gap: starts again from now, no burst
        self.assertEqual(p.due(29.9), 1)   # the old one
        self.assertEqual(p.due(30.0), 1)
        p.add(31.0, [2000] * 3)
        p.add(31.5, [500])        # backlog over 3 s: restart from now
        self.assertEqual(p.queue[-1], 31.5)

    def test_artifacts_and_hr(self):
        self.assertIsNone(S.artifact_pct([]))
        self.assertEqual(S.artifact_pct([600] * 19 + [5000]), 5.0)
        self.assertEqual(S.avg_hr([600] * 10 + [5000]), 100)
        self.assertIsNone(S.avg_hr([]))

    def test_alpha1_colours(self):
        cfg = {"a1_easy_low": 0.85, "a1_aet": 0.75}
        self.assertEqual(S.a1_colour(0.9, cfg), "green")
        self.assertEqual(S.a1_colour(0.85, cfg), "green")
        self.assertEqual(S.a1_colour(0.8, cfg), "yellow")
        self.assertEqual(S.a1_colour(0.7, cfg), "red")
        self.assertEqual(S.a1_colour(None, cfg), "grey")



class LostBeats(unittest.TestCase):
    """The per-beat artifact rule behind artifact_pct, the strap's lost_s / lost_60, and the screen line."""

    @staticmethod
    def beats(lost_at=(), n=200):
        """One beat per 0.6 s from t=0; the beats at the listed indexes read double (a missed beat)."""
        return [(i * 0.6, 1200 if i in lost_at else 600) for i in range(n)]

    def test_flagged_matches_artifact_pct(self):
        rr = [600] * 19 + [5000]
        self.assertEqual(S.flagged(rr), [False] * 19 + [True])
        for rr in ([600] * 30, [600] * 10 + [1200] + [600] * 10 + [1200] * 2 + [600] * 10, [600, 5000, 600]):
            self.assertEqual(S.artifact_pct(rr), round(100 * sum(S.flagged(rr)) / len(rr), 1))

    def test_lost_beats(self):
        b = self.beats(lost_at=(100, 150))               # lost beats at t = 60.0 and 90.0
        self.assertEqual(S.lost_beats(b, 119.0, 0.0), (29.0, 2))
        self.assertEqual(S.lost_beats(b, 150.0, 0.0), (60.0, 1))   # the beat at 60.0 is out of the last 60 s
        self.assertEqual(S.lost_beats(self.beats(), 119.0, 0.0), (None, 0))
        self.assertEqual(S.lost_beats(b[:90], 54.0, 0.0), (None, 0))   # nothing lost yet in this workout

    def test_gap_without_any_beat_counts_as_lost_now(self):
        b = self.beats()
        self.assertEqual(S.lost_beats(b, 119.0, 2.9), (None, 0))
        self.assertEqual(S.lost_beats(b, 125.0, 3.0), (0.0, 0))
        self.assertEqual(S.lost_beats(self.beats(lost_at=(100,)), 119.0, 6.0), (0.0, 1))

    def test_live_view_keys(self):
        import threading
        import types
        import strap
        old = strap.ENGINE, strap.T.get("rr_at")
        b = self.beats(lost_at=(100, 150))
        strap.ENGINE = types.SimpleNamespace(lock=threading.Lock(), collect=b[:195])
        strap.T["rr_at"] = b[194][0]
        try:
            v = strap.live_view(None, b[194][0] + 0.3)   # t = 116.7: the beats at 60.0 and 90.0 were lost
            self.assertEqual((v["lost_s"], v["lost_60"]), (26.7, 2))
            strap.ENGINE.collect = self.beats()[:195]
            v = strap.live_view(None, b[194][0] + 0.3)
            self.assertEqual((v["lost_s"], v["lost_60"]), (None, 0))
        finally:
            strap.ENGINE = old[0]
            if old[1] is None:
                strap.T.pop("rr_at", None)
            else:
                strap.T["rr_at"] = old[1]

    def test_strap_banner(self):
        import sys
        from unittest import mock
        for m in ("tkinter", "tkinter.font", "tkinter.ttk"):
            sys.modules.setdefault(m, mock.MagicMock())
        import screen
        a = screen.strap_banner({"lost_60": 12, "lost_s": 14})
        self.assertEqual(a, {"text": "Strap lost 12 beats in last min, last 14 s ago", "dir": "strap"})
        c = screen.strap_banner({"lost_60": 1, "lost_s": 15})
        self.assertEqual(c, {"text": "Strap lost 1 beat in last min, last 15 s ago", "dir": "up"})   # calm: it has stopped
        self.assertIsNone(screen.strap_banner({"lost_60": 0, "lost_s": 70, "art_level": "red", "art_pct": 9.0}))
        self.assertIsNone(screen.strap_banner({"lost_60": 0, "lost_s": None}))
        self.assertIsNone(screen.strap_banner(None))
        self.assertLessEqual(len(screen.strap_banner({"lost_60": 100, "lost_s": 59})["text"]), 50)


if __name__ == "__main__":
    unittest.main()


if __name__ == "__main__":
    unittest.main()
