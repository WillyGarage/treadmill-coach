#!/usr/bin/env python3
"""The no-regression gate: a coach that scores worse than scorecard_baseline.json on the same simulated
runs does not get installed. Run it before you install a changed coach.py.

  python3 ratchet.py check            # exit 1 if any gated number is worse than the baseline
  python3 ratchet.py check --update   # and, if it passes, make today's numbers the new baseline
  python3 ratchet.py baseline         # write the baseline from scratch (first time, or after a reviewed change
                                      # of what is measured; say why in the commit)

The baseline records which simulated runner it was measured on (scorecard_suite.body_model_id); `check` refuses to
compare numbers from two different runners and says to re-run `baseline` first. The baseline file is local
(gitignored): it depends on your settings, so each checkout measures its own.

How it compares: the suite (scorecard_suite.py) is rerun, and each number has a rule in RULES: "up" (higher is
better), "down" (lower is better), "zero" (must stay 0: no speed rise on an untrusted heart reading), "cap" (top
target: never more than baseline + 1 bpm), "info" (reported only). Tolerances are what run-to-run noise allows:
2 points on shares, 10% on rates.
"""
import json, os, subprocess, sys

HERE = os.path.dirname(os.path.abspath(__file__))
BASELINE = os.path.join(HERE, "scorecard_baseline.json")
sys.path.insert(0, HERE)

SHARE_TOL, RATE_TOL, CAP_TOL = 0.02, 0.10, 1.0
RULES = {
    "g1_driving_share": "up", "g1_guidance_min": "down", "g1_failed_commands": "info", "g1_untrusted_share": "info",
    "g1_rise_while_untrusted_mph": "zero", "g1_change_while_no_beats_mph": "zero",
    "g2_a1_smooth_near": "up", "g2_a1_under_075": "down", "g2_heart_within_2": "up",
    "g2_speed_changes_per_min": "down", "g2_speed_change_size": "info",
    "g3_weight_ge_half": "up", "g3_target_swing_per_10min": "down",
    "top_target": "cap", "top_heart": "info", "top_mph": "info", "top_target_over_hr85": "cap",
    "g2_speed_reversals_per_10min": "down", "g3_target_error_mean": "down", "g3_target_error_end": "info",
    "g3_start_target_error": "info", "g3_target_error_5min": "down", "g3_target_error_10min": "down",
    "g2_transition_heart_swing": "down", "g2_transition_reversals": "down", "climb_swing": "info", "flat_swing": "info",
    "sc_heart_within_2": "info", "sc_a1_smooth_near": "info",
    "g2_climb_heart_within_2": "up", "g2_climb_speed_changes_per_min": "down",   # the climb see-saw
    "g2_start_heart_within_2": "up", "g2_start_speed_changes_per_min": "down", "g2_start_reversals_per_10min": "down", "exit_overshoot_mph": "info", "exit_reversals": "info",
}
SHARES = {"g1_driving_share", "g2_a1_smooth_near", "g2_a1_under_075", "g2_heart_within_2", "g3_weight_ge_half", "g2_a1_near",
          "g2_start_heart_within_2", "g2_climb_heart_within_2"}




def worse(key, now, base):
    """-> None if fine, else a one-line reason."""
    rule = RULES.get(key, "info")
    if rule == "info" or now is None or base is None:
        return None
    if rule == "zero":
        return f"must stay 0, is {now:g}" if now > 1e-9 else None
    if rule == "cap":
        return f"{now:g} > {base:g} + {CAP_TOL:g}" if now > base + CAP_TOL else None
    tol = SHARE_TOL if key in SHARES else max(RATE_TOL * abs(base), 0.05)
    if rule == "up" and now < base - tol:
        return f"{now:.3g} < {base:.3g} (tolerance {tol:.2g})"
    if rule == "down" and now > base + tol:
        return f"{now:.3g} > {base:.3g} (tolerance {tol:.2g})"
    return None


def git_head():
    try:
        head = subprocess.run(["git", "-C", HERE, "rev-parse", "--short", "HEAD"], capture_output=True, text=True).stdout.strip()
        dirty = subprocess.run(["git", "-C", HERE, "status", "--porcelain", "--", "*.py"], capture_output=True, text=True).stdout.strip()
        return head + ("+uncommitted" if dirty else "")
    except Exception:
        return None


def measure():
    import scorecard_suite as S
    return S.run()


def save(r):
    r = dict(r, commit=git_head())
    json.dump(r, open(BASELINE, "w"), indent=1, sort_keys=True)


def check(update=False):
    if not os.path.exists(BASELINE):
        print("ratchet: no baseline yet; run `python3 ratchet.py baseline`")
        return 1
    base = json.load(open(BASELINE))
    import scorecard_suite as S
    was, cur = base.get("body_model"), S.body_model_id()
    if was != cur:
        print(f"ratchet: the simulated runner changed since the baseline ({was} -> {cur}): numbers from two runners can't be "
              f"compared. Measure the installed coach on the new runner first: python3 ratchet.py baseline")
        return 1
    now = measure()
    bad = []
    for part, m in base["parts"].items():
        for k, b in m.items():
            why = worse(k, now["parts"].get(part, {}).get(k), b)
            if why:
                bad.append(f"{part}.{k}: {why}")
    better = [f"{p}.{k} {base['parts'][p][k]:.3g} -> {v:.3g}" for p, m in now["parts"].items() for k, v in m.items()
              if RULES.get(k) in ("up", "down") and p in base["parts"] and k in base["parts"][p]
              and isinstance(v, (int, float)) and v != base["parts"][p][k]
              and ((RULES[k] == "up") == (v > base["parts"][p][k]))]
    if bad:
        print("ratchet: WORSE than the baseline (" + str(base.get("commit")) + "):\n  " + "\n  ".join(bad))
        return 1
    print("ratchet: no regression against " + str(base.get("commit")) + (("; better: " + "; ".join(better)) if better else ""))
    if update:
        save(measure())
        print("ratchet: baseline updated")
    return 0


if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else "check"
    if cmd == "baseline":
        save(measure())
        print("ratchet: baseline written")
        sys.exit(0)
    sys.exit(check("--update" in sys.argv))
