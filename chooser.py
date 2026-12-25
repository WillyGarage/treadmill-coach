"""Which workout runs: Jog, HIIT or the Max test, chosen from the treadmill itself with the incline.

The laptop can only see speed and incline changes, and only once the belt runs. The incline it sees
is the number on the console: it jumps the moment the wheel turns (0 -> 4 % in a few seconds, 0.5 to
1.5 % a reading), so counting notches cannot work. The choice is the LEVEL the incline is left at:
  - The planned workout is Wednesday = HIIT, every other day = Jog (the laptop's local date; an
    example default); the settings file's "workout_today" (jog | hiit) or a one-shot choice
    (jog | hiit | ramp, e.g. from a tray menu or next-workout.txt) overrides that. The Max test is
    never a default.
  - After START the belt crawls at its start speed for a choice window (12 s). Where the incline
    stands picks the workout: where it started = the planned one, 3 % higher = the second,
    6 % higher = the third (boundaries halfway, at 1.5 and 4.5). Order: the planned one, then the
    others in the order Jog, HIIT, Max test. Up moves on, down moves back; nothing is ever lost.
  - Every change of the incline holds the window open 8 s more (60 s at most); every change of
    workout beeps twice. When the window closes the workout showing starts; its warm-up puts the
    incline back to 0 with the countdown.
Pure logic: a listener feeds it readings; test_chooser.py drives it.
"""
import math

WINDOW_S, EXTEND_S, CAP_S = 12, 8, 60
ZONE_PCT = 3.0     # incline between one choice and the next
MOVED_PCT = 0.1    # an incline change smaller than this is not the runner
NAMES = {"jog": "Jog", "hiit": "HIIT", "ramp": "Max test"}
ORDER = ("jog", "hiit", "ramp")
STICKY = ("jog", "hiit")   # what the settings file's workout_today may name


def choices(planned):
    """The three workouts in the order the incline picks them: the planned one first."""
    return [planned] + [k for k in ORDER if k != planned]


def cycle(kind):
    """The tray's "Next workout" click: Jog, HIIT, Max test, Jog..."""
    return {"jog": "hiit", "hiit": "ramp"}.get(kind, "jog")


def default_kind(day):
    """Wednesday is HIIT."""
    return "hiit" if day.weekday() == 2 else "jog"


def planned_kind(day, override=None, cfg=None):
    """What the next workout will be: the one-shot choice (tray or next-workout.txt), then
    the settings file's "workout_today", then the weekday default."""
    if override in NAMES:
        return override
    w = (cfg or {}).get("workout_today")
    if w in STICKY:
        return w
    return default_kind(day)


def legend(planned, base=0.0):
    """"0 Jog · 3 HIIT · 6 Max test": the incline level for each workout."""
    return " · ".join(f"{base + i * ZONE_PCT:g} {NAMES[k]}" for i, k in enumerate(choices(planned)))


def switch_hint(kind):
    """The Ready screen's small line (before START)."""
    return f"To change, set the incline after START\n{legend(kind)}"


def link_drop_hold(rec, off):
    """True while the treadmill's Bluetooth link is down in the middle of a moving workout: the
    workout and its coach are kept, nothing is sent, and they carry on when readings come back.
    Without this, a short drop (a dozen seconds mid-climb) tears the workout down and the reconnect
    starts a new one, with its choice countdown and warm-up speed, so the belt jumps to the warm-up
    speed in the middle of a climb. A stopped belt or the recording ending (treadmill unseen for
    capture's grace, 90 s) still ends the workout as before.
    rec: the listener's last reading, off: its link-down flag."""
    if not off or not rec:
        return False
    return (rec.get("speed_kmh") or 0) > 0 and rec.get("belt", "running") == "running"


class Chooser:
    def __init__(self, kind, now, incline, why=""):
        self.kind, self.first, self.why = kind, kind, why
        self.order = choices(kind)
        self.start = now
        self.closes = now + WINDOW_S
        self.base = incline or 0.0       # the incline the window opened at (or the lowest seen since)
        self.last = self.base
        self.switches = 0
        self.switched_at = None

    def feed(self, now, incline):
        """A reading while the window is open. -> True if it changed the workout."""
        if incline is None or not self.is_open(now):
            return False
        if abs(incline - self.last) >= MOVED_PCT:      # the wheel is being turned: give the runner time
            self.last = incline
            self.closes = min(self.start + CAP_S, max(self.closes, now + EXTEND_S))
        if incline < self.base:
            self.base = incline          # started above 0 and came down: levels count from the lowest
        zone = int((incline - self.base + ZONE_PCT / 2 + 1e-9) // ZONE_PCT)
        kind = self.order[max(0, min(len(self.order) - 1, zone))]
        if kind == self.kind:
            return False
        self.kind = kind
        self.switches += 1
        self.switched_at = now
        return True

    def is_open(self, now):
        return now < self.closes

    def left(self, now):
        return max(0, math.ceil(self.closes - now - 1e-9))

    def view(self, now):
        name = NAMES[self.kind]
        return {"kind": self.kind, "name": name, "left": self.left(now), "switched": self.switches > 0,
                "line": f"Starting in {self.left(now)}",
                "hint": f"Incline: {legend(self.first, self.base)}"}
