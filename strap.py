"""Polar H10 heart strap listener. Runs inside the treadmill listener on its own thread with its
own asyncio loop, so nothing here can stall a workout recording. Windows only (Bluetooth, via
`bleak`). The maths is in strap_stress.py; the coaching rules are in coach.py.

What it does while the strap is worn:
- connects to the strap (by its "Polar H10" name, or by the Bluetooth address in the
  POLAR_H10_ADDRESS environment variable if you set one) and listens to the standard Heart Rate
  Measurement notifications: heart rate and the beat-to-beat (RR) intervals
- keeps the last hour of beats in memory, and every beat of the current treadmill workout
- live_view() turns those into what the coach and the full-screen display need during a workout:
  the 5-s and 15-s heart rate, alpha1 windows, lost-beat counts and strap-signal state

Nothing is written to disk by this file: the beats live in memory only.

Things worth knowing about the H10:
- It is invisible until worn (wet electrodes on skin), so we scan gently, forever.
- It must be connected with pair=True: unpaired it connects, sends nothing, then drops.

Never writes the treadmill's control point (that is another device entirely); toward the strap it
only subscribes to the standard notifications.
"""
import asyncio, collections, json, os, threading, time

import strap_stress as SS

ADDRESS = os.environ.get("POLAR_H10_ADDRESS", "").upper()   # optional; otherwise found by name
NAME_PREFIX = "Polar H10"
HR_CHAR = "00002a37-0000-1000-8000-00805f9b34fb"
BATTERY = "00002a19-0000-1000-8000-00805f9b34fb"

SCAN_S, SCAN_GAP_S = 15, 15   # it only advertises while worn; a gentle cadence costs nothing
QUIET_S = 30                  # no heart rate this long on a live link = it's off the chest
STUCK_S = 120                 # a Bluetooth call that hangs this long is abandoned and started over

HERE = os.path.dirname(os.path.abspath(__file__))

LOCK = threading.RLock()
T = {"connected": False, "hr": None, "hr_at": 0.0, "rr_at": 0.0, "battery": None, "last_seen": None,
     "last_disconnect": None, "error": None}
HOOKS = {"say": lambda m: None, "changed": lambda: None, "busy": lambda: False}
STAGE = {"name": "idle", "t": time.time()}
ENGINE = None
FRESH = [False]


def _stage(name):
    STAGE["name"], STAGE["t"] = name, time.time()


class Engine:
    """Beats in, windows out. No Bluetooth: test_strap.py drives it with synthetic beats."""

    def __init__(self):
        self.lock = threading.RLock()
        self.beats = collections.deque(maxlen=6000)      # (beat time, rr) about the last hour
        self.collect = None                               # list while a treadmill workout runs
        self.hr = None
        self.hr_t = 0.0

    def beat(self, t, hr, rrs):
        """One heart-rate notification at time t: bpm and the RR intervals (ms) in it."""
        with self.lock:
            self.hr, self.hr_t = hr, t
            bt, out = t, []
            for rr in reversed(rrs):  # the newest beat ends at the notification
                out.append((bt, rr))
                bt -= rr / 1000
            out.reverse()
            for b in out:
                self.beats.append(b)
                if self.collect is not None:
                    self.collect.append(b)

    def recent_beats(self, seconds, now=None):
        now = now or time.time()
        with self.lock:
            return [b for b in self.beats if b[0] >= now - seconds]


def live_hr(fresh_s=10):
    """Heart rate for the treadmill's full screen: the latest beat, or None if the strap
    isn't on or has gone quiet."""
    with LOCK:
        if T["connected"] and T["hr"] and time.time() - T.get("hr_at", 0) < fresh_s:
            return T["hr"]
    return None


def connected():
    with LOCK:
        return T["connected"]


# ---- treadmill -------------------------------------------------------------------------------

TM = {}
PULSE = SS.Pulse()
CFG_FILE = os.environ.get("TREADMILL_COACH_CONFIG", os.path.join(HERE, "coaching.json"))   # your settings; see coaching.example.json
CFG_DEFAULTS = {"a1_easy_low": 0.85, "a1_aet": 0.75, "warmup_s": 300, "dropout_warn_s": 3,
                "artifact_amber_pct": 3, "artifact_red_pct": 5}   # display cut-offs only: no heart rates in code
_CFG = {"mtime": None, "cfg": dict(CFG_DEFAULTS)}
_A1 = {"t": None, "w": None}


def coach_cfg():
    """The settings file merged over the display defaults; re-read when the file changes."""
    try:
        m = os.path.getmtime(CFG_FILE)
        if m != _CFG["mtime"]:
            with open(CFG_FILE, encoding="utf-8") as fh:
                _CFG["cfg"] = {**CFG_DEFAULTS, **json.load(fh)}
            _CFG["mtime"] = m
    except FileNotFoundError:
        pass
    except Exception as ex:
        if _CFG["mtime"] != "bad":
            _CFG["mtime"] = "bad"
            HOOKS["say"](f"strap: settings file unreadable, using defaults ({type(ex).__name__}: {ex})")
    return _CFG["cfg"]


def pulses_due(now=None):
    """Heartbeats that fell due since the last call (the screen's pulsing heart polls this)."""
    with LOCK:
        return PULSE.due(now or time.time())


def live_view(belt_start=None, now=None):
    """What the treadmill's full screen shows from the strap during a workout, or None when the
    strap hasn't sent a beat this workout. Keys: hr (5-s average), nobeat_s (seconds without a
    beat once over the warning limit, else 0), art_pct (share of beats dropped, last 60 s),
    lost_s (seconds since the last lost beat this workout, None if none; 0 while no beats come at
    all) and lost_60 (beats lost in the last 60 s),
    art_level (green / amber / red / none), a1, a1_state (green / yellow / red / warming /
    poor / none), sig (strap signal strength; always None here, no raw ECG is read)."""
    now = now or time.time()
    cfg = coach_cfg()
    with ENGINE.lock:
        if not ENGINE.collect:
            return None
        first = ENGINE.collect[0][0]
        tail = ENGINE.collect[-700:]   # well over 130 s of beats even at 220 bpm
    with LOCK:
        gap = now - T.get("rr_at", 0)
    recent = [b[1] for b in tail if b[0] >= now - 60]
    art = SS.artifact_pct(recent)
    lost_s, lost_60 = SS.lost_beats(tail, now, gap, cfg["dropout_warn_s"])
    v = {"nobeat_s": int(gap) if gap >= cfg["dropout_warn_s"] else 0,
         "hr": SS.avg_hr([b[1] for b in tail if b[0] >= now - 5]) if gap < 5 else None,
         "art_pct": art, "lost_s": lost_s, "lost_60": lost_60,
         "art_level": "none" if art is None else "red" if art > cfg["artifact_red_pct"]
         else "amber" if art > cfg["artifact_amber_pct"] else "green",
         "sig": None}
    step = cfg.get("a1_step_s", 5)   # a new window every 5 s (the coach smooths them)
    # From 1 minute after the strap's workout began the window grows with the beats it has (up to
    # the usual 2 minutes), so alpha1 shows early. It reads high while the heart is still climbing;
    # the coach ignores those (warm-up, heart moving across the window, or reaching before the belt started).
    k = int((now - first - 60) // step)
    if k >= 0:
        t = first + 60 + k * step
        if _A1["t"] != t:   # a new window closed: compute it once
            win = min(120.0, t - first)
            # dfa_at also gives "drift": how far the heart rate moved inside the window (highest minus
            # lowest quarter average). alpha1 is only trustworthy when that is small; the coach checks it.
            _A1["t"], _A1["w"] = t, SS.dfa_at(tail, t, window=win)
            _A1["w"]["win"] = win
    w = _A1["w"] if k >= 0 else None
    v["a1"] = w["alpha1"] if w else None
    v["a1_ok"] = bool(w and w["alpha1"] is not None and (w["artifact_pct"] or 0) <= cfg["artifact_red_pct"])
    v["a1_hr"], v["a1_t"] = (w["hr"], w["t"]) if w else (None, None)   # the coach's threshold follows these
    v["a1_drift"] = w.get("drift") if w else None
    v["a1_trend"] = w.get("trend") if w else None   # signed bpm/min inside the window (coach: bias + weight)
    v["a1_win"] = w.get("win") if w else None
    h_now = SS.avg_hr([b[1] for b in tail if b[0] >= now - 15])
    h_then = SS.avg_hr([b[1] for b in tail if now - 60 <= b[0] < now - 45])
    v["hr_slope"] = round((h_now - h_then) / 0.75, 1) if h_now and h_then and gap < 10 else None   # bpm per minute
    v["gap"] = gap
    v["hr15"] = SS.avg_hr([b[1] for b in tail if b[0] >= now - 15]) if gap < 10 else None
    if belt_start is None or now - belt_start < cfg["warmup_s"]:
        v["a1_state"] = "warming"
    elif w is None or w["alpha1"] is None:
        v["a1_state"] = "none"
    elif (w["artifact_pct"] or 0) > cfg["artifact_red_pct"]:
        v["a1_state"] = "poor"
    else:
        v["a1_state"] = SS.a1_colour(w["alpha1"], cfg)
    return v


def _treadmill(now, busy):
    """Start collecting every beat when a treadmill workout begins, stop when it ends."""
    if busy and not TM:
        TM["start"] = now
        _A1["t"] = _A1["w"] = None
        with ENGINE.lock:
            ENGINE.collect = []
        HOOKS["say"]("strap: treadmill workout, heart rate from the strap")
    elif not busy and TM:
        TM.pop("start")
        with ENGINE.lock:
            ENGINE.collect = None
        HOOKS["say"]("strap: treadmill workout over")


# ---- the connection -----------------------------------------------------------------------------

async def _session():
    from bleak import BleakClient, BleakScanner

    def ours(d, a):
        return (ADDRESS and (d.address or "").upper() == ADDRESS) or (a.local_name or d.name or "").startswith(NAME_PREFIX)

    _stage("scanning")
    rssi = None

    def seen(d, a):
        nonlocal rssi
        if ours(d, a):
            rssi = a.rssi
            return True
        return False

    dev = await BleakScanner.find_device_by_filter(seen, timeout=SCAN_S)
    if not dev:
        return False
    _stage("connecting")
    # After the listener restarts, Windows sometimes hands back the old link with an empty
    # service list once ("Characteristic 2a37 was not found"); the next try re-reads them.
    fresh, FRESH[0] = FRESH[0], False
    async with BleakClient(dev, pair=True, timeout=30,
                           winrt={"use_cached_services": False} if fresh else {}) as c:
        _stage("setting up")
        rx = {"t": time.time(), "got": False}

        def on_hr(_c, data):
            try:
                hr, rrs = SS.parse_hr(data)
            except Exception:
                return
            now = time.time()
            rx["t"], rx["got"] = now, True
            with LOCK:
                T["hr"], T["hr_at"] = hr, now
                if rrs:
                    T["rr_at"] = now
                    PULSE.add(now, rrs)
            ENGINE.beat(now, hr, rrs)

        def on_battery(_c, data):
            if data:
                with LOCK:
                    was, T["battery"] = T["battery"], data[0]
                if was != data[0]:
                    HOOKS["say"](f"strap: battery {data[0]}%")

        await c.start_notify(HR_CHAR, on_hr)
        try:
            on_battery(None, await c.read_gatt_char(BATTERY))
            await c.start_notify(BATTERY, on_battery)
        except Exception:
            pass
        with LOCK:
            T["connected"], T["error"] = True, None
        HOOKS["say"](f"strap: connected (signal {rssi}, battery {T['battery']}%)")
        HOOKS["changed"]()
        last_min = 0
        while c.is_connected:
            _stage("listening")
            await asyncio.sleep(1)
            now = time.time()
            if now - rx["t"] > QUIET_S:
                HOOKS["say"]("strap: no heart rate for 30 s (off the chest?), disconnecting")
                break
            _treadmill(now, HOOKS["busy"]())
            if now - last_min > 60:
                last_min = now
                with LOCK:
                    T["last_seen"] = rx["t"]
    return rx["got"]


async def _run():
    told = False
    while True:
        wait = SCAN_GAP_S
        try:
            task = asyncio.ensure_future(_session())
            _stage("starting")
            while not task.done():
                await asyncio.wait({task}, timeout=5)
                if not task.done() and time.time() - STAGE["t"] > STUCK_S:
                    HOOKS["say"](f"strap: stuck while {STAGE['name']} for {int(time.time() - STAGE['t'])} s, starting over")
                    task.cancel()
                    await asyncio.wait({task}, timeout=10)
                    raise TimeoutError("stuck")
            got = task.result()
            if got:
                told = False
        except (Exception, asyncio.CancelledError) as ex:
            FRESH[0] = "not found" in str(ex)
            if not told:
                HOOKS["say"](f"strap: can't reach it ({type(ex).__name__}: {ex}); retrying quietly")
                told = True
            wait = SCAN_GAP_S   # e.g. right after a restart Windows hands back a stale link once
        with LOCK:
            was, T["connected"] = T["connected"], False
            if was:
                T["last_disconnect"] = time.time()
                T["hr"] = None
        if was:
            HOOKS["say"]("strap: disconnected")
            HOOKS["changed"]()
        if TM and not HOOKS["busy"]():
            _treadmill(time.time(), False)
        await asyncio.sleep(wait)


def start(say, changed, busy):
    """Called once by the listener. Never raises into the caller."""
    global ENGINE
    HOOKS.update(say=say, changed=changed, busy=busy)
    ENGINE = Engine()

    def thread():
        while True:
            try:
                asyncio.run(_run())
            except BaseException:
                import traceback
                say("STRAP WORKER CRASHED (treadmill unaffected), restarting in 60 s\n" + traceback.format_exc())
                time.sleep(60)

    threading.Thread(target=thread, daemon=True, name="strap").start()
