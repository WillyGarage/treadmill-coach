"""Exploratory capture: dump the treadmill's whole GATT table, read every
readable characteristic, and log every notification/indication from every
service (FTMS and vendor) for a fixed window. Runs on Windows Python with the
`bleak` package installed.

Read-only apart from the CCCD writes that subscribing requires, with one exception:
send() writes the FTMS Control Point (0x2AD9), and only a coaching listener calls it,
only for a workout the runner chose to coach.
Our writes are logged as "c0a9 <hex>" lines and coaching state as "c0ac <hex>" (note()).
Skips Apple's 0xFE13 service (GymKit; needs pairing and may raise a Windows
pairing prompt).

Stops when the window ends, or (default) once the treadmill has sent workout
data and then disappears for --grace seconds, i.e. it was switched off.

Output in --out: <start>-gatt.json (table + reads) and <start>-notify.log
("iso_time char_uuid hex" per line). Parse 0x2ACD lines with ftms_parse.parse.
"""
import argparse, asyncio, datetime, json, os, time
from bleak import BleakClient, BleakScanner

NAME_PREFIX = "HZ_"
FTMS = "00001826-0000-1000-8000-00805f9b34fb"
FIRST_DATA = 20  # s; after the treadmill reports started (2ada 04), its first reading comes within a few s
IDLE_REFRESH = 60  # s connected with nothing heard at all: reconnect quietly with fresh services
# This treadmill's console firmware sends NO readings until START. Connected and silent
# is normal ("Ready"), so it is not an error; we only refresh the link now and then in case
# Windows handed back stale handles, and only once nothing at all has arrived.
STARTED_SEEN = [False]   # this capture saw the belt start (2ada 04): a capture with no data is a real fault
SILENT = 120     # s without a reading mid-session = stalled (normal gaps run up to ~60 s)
HALT_SILENT = 1800  # ...but a paused/stopped belt sends nothing at all (a 5-minute pause must not raise an alarm)
SKIP_SERVICES = {"0000fe13-0000-1000-8000-00805f9b34fb"}


def now():
    return datetime.datetime.now().isoformat(timespec="milliseconds")


async def find(timeout):
    return await BleakScanner.find_device_by_filter(
        lambda d, a: (d.name or a.local_name or "").startswith(NAME_PREFIX),
        timeout=timeout)


CP = "00002ad9-0000-1000-8000-00805f9b34fb"
MAX_MPH, MAX_INCLINE = 8.0, 15.0   # hard ceiling on anything send() will write (spec 3.3)
CONTROL = {}   # while connected: client, loop, log, replies (Control Point indications)
RESULTS = {1: "success", 2: "not supported", 3: "invalid parameter", 4: "failed", 5: "control not permitted"}

GOT_DATA = False
HOOK = None  # optional fn(event, payload): "connected", "data" (0x2ACD bytes), "disconnected"


def hook(event, payload=None):
    if HOOK:
        try:
            HOOK(event, payload)
        except Exception:
            pass  # a status display must never break the recording


def _check(payload):
    if not payload or len(payload) != (1 if payload[0] == 0x00 else 3):
        raise ValueError("bad payload length")
    op = payload[0]
    if op == 0x02 and not 0.5 - 0.05 <= int.from_bytes(payload[1:3], "little") / 100 / 1.609344 <= MAX_MPH + 0.05:
        raise ValueError("speed outside 0.5-8.0 mph")
    if op == 0x03 and not 0 <= int.from_bytes(payload[1:3], "little", signed=True) / 10 <= MAX_INCLINE:
        raise ValueError("incline outside 0-15%")
    if op not in (0x00, 0x02, 0x03):
        raise ValueError(f"op 0x{op:02x} not allowed")   # never start/stop the belt from here


async def _send(payload):
    c, q = CONTROL["client"], CONTROL["replies"]
    while not q.empty():
        q.get_nowait()
    CONTROL["log"].write(f"{now()} c0a9 {payload.hex()}\n"); CONTROL["log"].flush()
    await c.write_gatt_char(CP, payload, response=True)
    end = time.time() + 3
    while time.time() < end:
        r = await asyncio.wait_for(q.get(), max(0.1, end - time.time()))
        if len(r) >= 3 and r[0] == 0x80 and r[1] == payload[0]:
            return r[2]
    raise TimeoutError("no reply")


def send(payload, timeout=6):
    """From another thread: write the Control Point, wait for its reply. -> result code
    (1 = success). Raises if not connected, over a ceiling, or no reply."""
    payload = bytes(payload)
    _check(payload)
    ctl = dict(CONTROL)
    if not ctl:
        raise ConnectionError("treadmill not connected")
    fut = asyncio.run_coroutine_threadsafe(_send(payload), ctl["loop"])
    try:
        return fut.result(timeout)
    except BaseException:
        fut.cancel()   # never let a late write land after the caller gave up
        raise


def note(code, payload):
    """From another thread: add a "<code> <hex>" line to this capture's log."""
    ctl = dict(CONTROL)
    if ctl:
        def w():
            ctl["log"].write(f"{now()} {code} {bytes(payload).hex()}\n"); ctl["log"].flush()
        ctl["loop"].call_soon_threadsafe(w)


class Idle(Exception):
    """Connected, treadmill on but not started, nothing heard yet: refresh the link quietly."""


class NoFTMS(Exception):
    """Connected but no workout readings: Windows sometimes hands back a stale,
    partial service list (only Generic Attribute, so a whole workout records
    nothing). The caller reconnects with fresh services."""


STALE = [False]  # set before raising NoFTMS, in case the disconnect on the way out raises over it


def stale(msg):
    STALE[0] = True
    return NoFTMS(msg)


async def session(dev, log, out_stem, end, first, fresh=False):
    gone = asyncio.Event()
    # fresh: ask the treadmill for its services again instead of Windows' cache
    winrt = {"use_cached_services": False} if fresh else {}
    async with BleakClient(dev, timeout=30, disconnected_callback=lambda _: gone.set(),
                           winrt=winrt) as c:
        log.write(f"{now()} connected{' (fresh services)' if fresh else ''}\n"); log.flush()
        if not any(s.uuid == FTMS for s in c.services):
            raise stale("no fitness machine service in "
                         + ",".join(s.uuid[4:8] for s in c.services) + "; reconnecting")
        hook("connected")
        got_first = asyncio.Event()
        last = [time.time()]
        heard = [False]           # any notification at all on this connection
        started_at = [None]       # when the treadmill said started (2ada 04)
        halted = [False]   # the treadmill said paused/stopped (2ada 02 xx) and hasn't restarted
        table = []
        for s in c.services:
            svc = {"uuid": s.uuid, "desc": s.description, "chars": []}
            for ch in s.characteristics:
                e = {"uuid": ch.uuid, "desc": ch.description, "props": ch.properties}
                if s.uuid not in SKIP_SERVICES and "read" in ch.properties:
                    try:
                        e["value_hex"] = (await c.read_gatt_char(ch)).hex()
                    except Exception as ex:
                        e["read_error"] = f"{type(ex).__name__}: {ex}"
                svc["chars"].append(e)
            table.append(svc)
        if first:
            with open(out_stem + "-gatt.json", "w") as fh:
                json.dump({"device": dev.name, "address": dev.address, "time": now(),
                           "services": table}, fh, indent=2)

        def handler(uuid):
            def cb(_, data):
                global GOT_DATA
                heard[0] = True
                if uuid[4:8] == "2acd":
                    GOT_DATA = True
                    got_first.set()
                    last[0] = time.time()
                    hook("data", bytes(data))
                elif uuid[4:8] == "2ad9" and CONTROL:
                    CONTROL["replies"].put_nowait(bytes(data))
                elif uuid[4:8] in ("2ada", "2ad3"):
                    if uuid[4:8] == "2ada" and data:
                        if data[0] == 0x02:
                            halted[0] = True
                        elif data[0] == 0x04:
                            halted[0], last[0] = False, time.time()
                            started_at[0] = time.time()
                            STARTED_SEEN[0] = True
                    hook("status" if uuid[4:8] == "2ada" else "training", bytes(data))
                log.write(f"{now()} {uuid[4:8]} {bytes(data).hex()}\n"); log.flush()
            return cb

        for s in c.services:
            if s.uuid in SKIP_SERVICES:
                continue
            for ch in s.characteristics:
                if {"notify", "indicate"} & set(ch.properties):
                    try:
                        await c.start_notify(ch, handler(ch.uuid))
                        log.write(f"{now()} subscribed {ch.uuid[4:8]} ({s.uuid[4:8]})\n")
                    except Exception as ex:
                        log.write(f"{now()} subscribe_failed {ch.uuid[4:8]} {type(ex).__name__}: {ex}\n")
        log.flush()
        CONTROL.update(client=c, loop=asyncio.get_running_loop(), log=log, replies=asyncio.Queue())
        t0 = time.time()
        while not got_first.is_set() and not gone.is_set() and time.time() < end:
            if started_at[0] and time.time() - started_at[0] > FIRST_DATA:
                raise stale(f"started but no readings within {FIRST_DATA} s; reconnecting")
            if not heard[0] and time.time() - t0 > IDLE_REFRESH:
                raise Idle(f"on, not started, nothing heard for {IDLE_REFRESH} s; refreshing the link")
            try:
                await asyncio.wait_for(got_first.wait(), 1)
            except asyncio.TimeoutError:
                pass
        while not gone.is_set() and time.time() < end:
            try:
                await asyncio.wait_for(gone.wait(), max(1, min(10, end - time.time())))
            except asyncio.TimeoutError:
                if time.time() - last[0] > (HALT_SILENT if halted[0] else SILENT):
                    raise stale(f"no readings for {SILENT} s; reconnecting")
    log.write(f"{now()} {'disconnected' if gone.is_set() else 'window ended'}\n"); log.flush()
    hook("disconnected")
    return gone.is_set()


async def main(args):
    """Returns the notify log path. With --wait, scans indefinitely and only
    opens the log (and starts the --minutes clock) once the treadmill appears,
    so an always-on listener leaves no empty files behind."""
    global GOT_DATA
    GOT_DATA = False
    STARTED_SEEN[0] = False
    if args.wait:
        dev = None
        while not dev:
            dev = await find(20)
    end = time.time() + args.minutes * 60
    stem = os.path.join(args.out, datetime.datetime.now().strftime("%Y-%m-%dT%H%M%S"))
    first = True
    fresh = False
    tries = 0
    with open(stem + "-notify.log", "a") as log:
        log.write(f"{now()} waiting for treadmill\n"); log.flush()
        while time.time() < end:
            if not (args.wait and first):
                dev = await find(min(20, max(1, end - time.time())))
            if not dev:
                continue
            STALE[0] = False
            try:
                await session(dev, log, stem, end, first, fresh)
            except Exception as ex:
                log.write(f"{now()} {'idle' if isinstance(ex, Idle) else 'error'} {type(ex).__name__}: {ex}\n"); log.flush()
                if isinstance(ex, Idle):
                    hook("idle")
                    fresh = True
                    await asyncio.sleep(2)
                    continue  # still not a session: keep first, keep the gatt.json slot
                if isinstance(ex, NoFTMS) or STALE[0]:
                    tries += 1
                    hook("no_data", tries)
                    fresh = True
                    await asyncio.sleep(2)
                    if not GOT_DATA:
                        continue  # not a real session yet: keep first, keep the gatt.json slot
            else:
                tries = 0
            finally:
                CONTROL.clear()
            first = False
            # In --wait mode a connect with no workout (switched on, never
            # started) also ends the capture, so the listener re-arms.
            if (GOT_DATA or args.wait) and not args.keep_going and not await find(args.grace):
                log.write(f"{now()} treadmill off\n")
                break
            await asyncio.sleep(2)
        log.write(f"{now()} done\n")
    return stem + "-notify.log"


def parser():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", required=True)
    ap.add_argument("--minutes", type=float, default=120, help="hard stop")
    ap.add_argument("--grace", type=int, default=90, help="seconds unseen = switched off")
    ap.add_argument("--keep-going", action="store_true", help="record the whole window")
    ap.add_argument("--wait", action="store_true",
                    help="wait indefinitely; the --minutes clock starts at first connect")
    return ap


if __name__ == "__main__":
    print(asyncio.run(main(parser().parse_args())))
