#!/usr/bin/env python3
"""The coach's fixed scorecard, one number per goal, from simulated runs. ratchet.py compares it with
scorecard_baseline.json and refuses a coach that scores worse.

  python3 scorecard_suite.py [--json out.json] [--quick]

Goals (see the [G1]..[G5] tags in coach.py):
  G1 never send the runner off the belt: the coach keeps driving (driving share, failed commands, minutes in
     guidance), and holds speed on a heart reading it can't trust (no speed rise while untrusted).
  G2 alpha1 drives the belt tightly at the aim without being jerky (alpha1 near the aim, time too hard,
     heart on target, speed changes per minute and their size).
  G3 the target follows alpha1, using every reading (share of readings with weight >= 0.5, target swing).

Parts (all use the coach.py in this folder, test_coach.CFG, and coaching.json on top if you have one):
  closed   the coach drives sim_coach.ExampleRunner (a made-up runner: heart lag that rises faster than it
           falls, alpha1 with the day's 0.85 point, an early dip, a slow wander and per-day reading noise)
           through a whole 40-min workout, many seeds; the switch part (heart swing and speed reversals in
           the 4 min after each incline switch) comes from these runs
  bias     the same with twice the corrected rising-heart bias (the feedback runaway, made worse)
  drops    the same with 15% of commands getting no reply (half of those the belt does anyway)
  lost     the same with lost-beat bursts (20 s every 3 min) and a 30-s strap gap every 5 min
  shift    the same with the day's 0.85 point starting 8 bpm over the start target and then dropping at the climb
Writes nothing unless --json is given.
"""
import argparse, json, os, random, statistics as st, sys
from concurrent.futures import ProcessPoolExecutor

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)


def live_cfg():
    import test_coach
    cfg = json.loads(json.dumps(test_coach.CFG))
    try:
        live = json.load(open(os.path.join(HERE, "coaching.json")))
        for k, v in live.items():
            if k == "easy_day":
                cfg["easy_day"].update(v)
            elif not k.startswith("_") and not isinstance(v, dict):
                cfg[k] = v
    except FileNotFoundError:
        pass
    return cfg


# ---- closed loop against the example runner --------------------------------------------------------------
SEEDS = tuple(range(1, 73))   # many seeds: on fewer the lost-beat case varies by more than its 2-point tolerance
QUICK_SEEDS = (1, 2, 3, 4)


def body_for(seed, fault=None):
    """The simulated runner for this seed: sim_coach.ExampleRunner, its day (heart level, the 0.85 point, the early
    dip, reading noise) drawn from the spread in sim_coach.SIM_DEFAULTS. fault "bias": the rising-heart bias at
    twice what the coach corrects, so half of it gets past the coach's correction."""
    import sim_coach
    return sim_coach.ExampleRunner(seed=seed, hr0=75.0, rise_scale=2.0 if fault == "bias" else 1.0)


def true85(b):
    """Where alpha1 reads 0.85 for this runner right now (it moves inside a workout)."""
    return b.point85()


def body_model_id():
    """Which simulated runner the numbers come from: changes whenever sim_coach.SIM_DEFAULTS does (ratchet.py checks)."""
    import hashlib
    import sim_coach
    p = sim_coach.sim_params()
    return "ExampleRunner-" + hashlib.sha1(json.dumps(p, sort_keys=True).encode()).hexdigest()[:10]


def _revs(sp, within=60):
    rev, last, last_i = 0, 0, -99
    for i, (x, y) in enumerate(zip(sp, sp[1:])):
        if abs(y - x) >= 0.05:
            d = 1 if y > x else -1
            if last and d != last and i - last_i <= within:
                rev += 1
            last, last_i = d, i
    return rev


def _moves(rows):
    """Speed changes (size of each) over consecutive rows. The 0.1-mph steps of one glide (the speed following the deck
    after an incline switch, coach.glide) are one move: a planned one-way ramp, not the belt hunting."""
    out, seen = [], set()
    for a, b in zip(rows, rows[1:]):
        d = abs(b["mph"] - a["mph"])
        if d < 0.05:
            continue
        g = b.get("glide")
        if g is not None:
            if g in seen:
                out[-1] += d
                continue
            seen.add(g)
        out.append(d)
    return out


def closed(seed, fault=None, minutes=40, cfg_over=None, const_over=None):
    """The coach drives the ExampleRunner through a whole Jog (warm-up, 15 min flat, 15 min climb, flat). -> metrics.
    fault: None / "shift" (the day's 0.85 point starts 8 over the start target and drops 12 within 2 min of the climb) /
    "bias" / "drops" (15% of commands get no reply, half of those the belt does anyway) / "lost" (20-s lost-beat
    bursts every 3 min, a 30-s strap gap every 5 min).
    cfg_over / const_over: easy_day settings / coach.py constants to try."""
    import coach
    import sim_coach
    saved = {k: getattr(coach, k) for k in (const_over or {})}
    for k, v in (const_over or {}).items():
        setattr(coach, k, v)
    try:
        cfg = live_cfg()
        cfg["easy_day"].update(cfg_over or {})
        rng = random.Random(1000 + seed)
        b = body_for(seed, fault)
        # start where the real start rule would (the day's point, missed by the runner's start_err_sd), or at a fixed
        # made-up start when that is 0
        se = getattr(b, "P", {}).get("start_err_sd", 0)
        thr0 = round(b.hr85 + 5 + random.Random(3000 + seed).gauss(0.0, se), 1) if se else 135.0
        if fault == "shift":   # the point runs ~8 over the start, then falls ~12 within 2 min of the climb
            thr0, b.shift = thr0 - 8.0, (18.0, -12.0, 2.0)
        c = coach.EasyCoach(cfg, 0.0, threshold=thr0)
        mph, inc, w = 0.5, 0.0, None
        rows, weights, unt_rise, gap_rise = [], [], 0.0, 0.0
        trace = []
        aim = cfg["easy_day"].get("a1_target", 0.85)
        for t in range(1, minutes * 60):
            b.step(mph, inc)
            lost = None
            strap_gap, hr15 = 0.5, b.hr15()
            hr5 = round(sum(b.meas[-5:]) / len(b.meas[-5:]))
            if fault == "lost":
                if t > 360:                             # a 20-s burst of lost beats every 3 min
                    lost = 0.0 if t % 180 < 20 else float(t % 180 - 20)
                if t > 400 and t % 300 < 30:
                    strap_gap, hr15, hr5 = 10.0 + t % 300, None, None   # strap reconnecting: no beats at all
            if t % 5 == 0:
                w = b.window()
                if w and c.phase != "warmup":
                    weights.append(coach.a1_weight(w.get("trend"), w.get("drift")))
            a1, a1_hr, a1_t, drift = (w["alpha1"], w["hr"], w["t"], w["drift"]) if w else (None,) * 4
            trend = w.get("trend") if w else None
            before = mph
            gid = id(c.glide) if getattr(c, "glide", None) else None
            for act in c.tick(float(t), mph, inc, True, hr15, a1, w is not None, strap_gap, a1_hr, a1_t, drift, 0.0,
                              lost_s=lost, hr5=hr5, a1_trend=trend):
                if act[0] not in ("speed", "incline") or c.mode != "auto":
                    continue
                if fault == "drops" and c.phase != "warmup" and rng.random() < 0.15:
                    c.failed("injected: no reply", float(t), act)
                    if rng.random() < 0.5:
                        continue                       # the belt didn't get it either
                elif hasattr(c, "sent_ok"):
                    c.sent_ok()
                if act[0] == "speed":
                    mph = act[1]
                else:
                    inc = act[1]
            if fault == "lost" and c.phase != "warmup":
                if c.untrusted:
                    unt_rise = max(unt_rise, mph - before)
                if hr15 is None:
                    gap_rise = max(gap_rise, abs(mph - before))
            trace.append((float(t), hr15 if hr15 is not None else b.hr15(), mph, inc, c.phase))
            if c.phase != "warmup" and hr15 is not None:
                rows.append({"t": t, "target": c.target(), "hr": hr15, "mph": mph, "a1s": c.a1_smooth,
                             "a1": w["alpha1"] if w and t % 5 == 0 else None, "auto": c.mode == "auto",
                             "untrusted": bool(getattr(c, "untrusted", False)), "phase": c.phase,
                             "glide": gid or (id(c.glide) if getattr(c, "glide", None) else None), "p85": true85(b), "ff": getattr(c, "_ff", lambda: 0.0)()})
        after = [r for r in rows if r["t"] >= 480]
        steered = [r for r in rows if r["phase"] in ("steady", "climb", "flat")]
        # the start: the 10 min after warm-up (the speed loop can hunt there)
        t_we = c.warm_end_s if c.warm_end_s is not None else 300
        start = [r for r in steered if r["t"] < t_we + 600]
        # the climb's 15 minutes (the speed can see-saw there)
        climb = [r for r in steered if r["phase"] == "climb"][:900]
        cl_sp = [r["mph"] for r in climb]
        st_sp = [r["mph"] for r in start]
        st_ch = len(_moves(start))
        sp = [r["mph"] for r in after]
        ch = _moves(after)
        rev, last, last_i = 0, 0, -99
        for i, (x, y) in enumerate(zip(sp, sp[1:])):
            if abs(y - x) >= 0.05:
                d = 1 if y > x else -1
                if last and d != last and i - last_i <= 60:
                    rev += 1
                last, last_i = d, i
        a1s = [r["a1s"] for r in after if r["a1s"] is not None]
        raw = [r["a1"] for r in after if r["a1"] is not None]
        tg = [r["target"] + r["ff"] for r in after]    # waves of the day's level, not the planned early ramp
        blocks = [tg[i:i + 600] for i in range(0, len(tg) - 299, 600)]
        sw = {}
        for ph in ("climb", "flat"):
            t_s = next((r[0] for r in trace if r[4] == ph), None)
            if t_s is not None:
                sw[ph] = sim_coach.switch_score(trace, t_s)
        return {"g1_driving_share": sum(r["auto"] for r in rows) / len(rows),
                "g1_failed_commands": c.cmd_failed if hasattr(c, "cmd_failed") else 0,
                "g1_guidance_min": getattr(c, "guidance_s", 0.0) / 60,
                "g1_untrusted_share": sum(r["untrusted"] for r in rows) / len(rows),
                "g1_rise_while_untrusted_mph": unt_rise, "g1_change_while_no_beats_mph": gap_rise,
                "g2_a1_smooth_near": sum(abs(a - aim) <= 0.07 for a in a1s) / max(1, len(a1s)),
                "g2_a1_under_075": sum(a < 0.75 for a in raw) / max(1, len(raw)),
                "g2_heart_within_2": sum(abs(r["hr"] - r["target"]) <= 2 for r in after) / len(after),
                "g2_speed_changes_per_min": len(ch) / (len(sp) / 60),
                "g2_speed_reversals_per_10min": rev / (len(sp) / 600),
                "g2_speed_change_size": st.mean(ch) if ch else 0.0,
                "g3_weight_ge_half": sum(x >= 0.5 for x in weights) / max(1, len(weights)),
                "g3_target_swing_per_10min": st.mean(max(x) - min(x) for x in blocks) if blocks else 0.0,
                "g3_target_error_10min": abs(next(r["target"] - r["p85"] for r in rows if r["t"] >= 600)),
                "g3_target_error_end": abs(rows[-1]["target"] - rows[-1]["p85"]),
                "g3_target_error_mean": st.mean(abs(r["target"] - r["p85"]) for r in after),
                # every steered second, from the end of warm-up
                "sc_heart_within_2": sum(abs(r["hr"] - r["target"]) <= 2 for r in steered) / max(1, len(steered)),
                "sc_a1_smooth_near": sum(abs(r["a1s"] - aim) <= 0.07 for r in steered if r["a1s"] is not None)
                / max(1, sum(r["a1s"] is not None for r in steered)),
                "climb_swing": sw.get("climb", (None, None))[0], "flat_swing": sw.get("flat", (None, None))[0],
                "climb_reversals": sw.get("climb", (None, None))[1], "flat_reversals": sw.get("flat", (None, None))[1],
                "g2_climb_heart_within_2": sum(abs(r["hr"] - r["target"]) <= 2 for r in climb) / max(1, len(climb)),
                "g2_climb_speed_changes_per_min": len(_moves(climb)) / max(1.0, len(climb) / 60),
                "g2_start_heart_within_2": sum(abs(r["hr"] - r["target"]) <= 2 for r in start) / max(1, len(start)),
                "g2_start_speed_changes_per_min": st_ch / max(1.0, len(start) / 60),
                "g2_start_reversals_per_10min": _revs(st_sp, 120) / max(0.1, len(start) / 600),
                "top_target": max(r["target"] for r in rows), "top_heart": max(r["hr"] for r in rows),
                "top_mph": max(r["mph"] for r in rows),
                # warm-up exit (info: speed overshoot in the 3 min after warm-up)
                "exit_overshoot_mph": max(r["mph"] for r in rows if r["t"] < 480) - st.mean(r["mph"] for r in rows if 600 <= r["t"] < 900),
                "exit_reversals": _revs([r["mph"] for r in rows if r["t"] < 480])}
    finally:
        for k, v in saved.items():
            setattr(coach, k, v)


def mean_of(rows):
    keys = rows[0].keys()
    return {k: round(st.mean(r[k] for r in rows if r[k] is not None), 4) for k in keys
            if any(r[k] is not None for r in rows)}


def run(quick=False, cfg_over=None, const_over=None):
    seeds = QUICK_SEEDS if quick else SEEDS
    out = {"parts": {}}
    with ProcessPoolExecutor(max_workers=min(12, os.cpu_count() or 2)) as ex:
        jobs = {f"{part}:{seed}": ex.submit(closed, seed, None if part == "closed" else part, 40, cfg_over, const_over)
                for part in ("closed", "bias", "drops", "lost", "shift") for seed in seeds}
        res = {k: j.result() for k, j in jobs.items()}
    for part in ("closed", "bias", "drops", "lost", "shift"):
        rows = [res[f"{part}:{s}"] for s in seeds]
        m = mean_of([{k: v for k, v in r.items() if not k.startswith(("climb_", "flat_"))} for r in rows])
        m["top_target_over_hr85"] = round(max(r["top_target"] - body_for(s, part).hr85 for r, s in zip(rows, seeds)), 1)
        m.pop("top_target", None)
        m["top_heart"] = round(max(r["top_heart"] for r in rows), 1)
        out["parts"][part] = m
    cl = [res[f"closed:{s}"] for s in seeds]
    out["parts"]["switch"] = {"g2_transition_heart_swing": round(st.mean((r["climb_swing"] + r["flat_swing"]) / 2 for r in cl), 3),
                              "g2_transition_reversals": round(st.mean((r["climb_reversals"] + r["flat_reversals"]) / 2 for r in cl), 3),
                              "climb_swing": round(st.mean(r["climb_swing"] for r in cl), 3),
                              "flat_swing": round(st.mean(r["flat_swing"] for r in cl), 3)}
    out["body_model"] = body_model_id()
    return out


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--json")
    ap.add_argument("--quick", action="store_true")
    a = ap.parse_args()
    r = run(a.quick)
    for part, m in r["parts"].items():
        print(f"{part:7s} " + ", ".join(f"{k} {v:.3g}" if isinstance(v, float) else f"{k} {v}" for k, v in m.items()))
    if a.json:
        json.dump(r, open(a.json, "w"), indent=1)
