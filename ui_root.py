"""The one tkinter root for the whole listener.

Several windows each running their own tk.Tk() interpreter on their own thread is a known
source of cross-blocking on Windows: the workout screen can freeze for tens of seconds
mid-workout while Bluetooth keeps recording. So there is one hidden Tk root on one
thread ("ui"); the full-screen status (screen.py) and any other window is a Toplevel on it.

  start(log)   start the root once (later calls are no-ops); never raises
  call(fn)     run fn on the UI thread soon; safe from any thread, never raises
  root()       the Tk root; only for code already running on the UI thread

A stall watchdog runs beside it: the UI thread stamps the time every 250 ms, and a separate
thread logs "screen stalled N.N s" with the UI thread's stack once per stall (so the next
freeze names its cause), then "screen recovered after N.N s".

A UI exception must never take the listener or a recording down: every call is guarded,
the root logs callback errors instead of printing them (pythonw has no stderr), and a
mainloop that dies is restarted.
"""
import os, queue, sys, threading, time, traceback

STAMP_MS = 250      # how often the UI thread says it is alive
STALL_S = 1.0       # older than this and the UI is stalled
POLL_MS = 50        # how often queued calls are run

_q = queue.Queue()
_lock = threading.Lock()
_root = None
_thread = None
_log = lambda msg: None
_stamp = [time.monotonic()]


def _say(msg):
    try:
        _log(msg)
    except Exception:
        pass


def start(log=None):
    """Start the UI thread and the watchdog once. Returns True if they are (or were) started."""
    global _thread, _log
    with _lock:
        if log and _thread is None:
            _log = log
        if _thread is not None:
            return True
        try:
            _thread = threading.Thread(target=_run, daemon=True, name="ui")
            _thread.start()
            threading.Thread(target=_watchdog, daemon=True, name="ui-watchdog").start()
            return True
        except Exception as ex:
            _say(f"ui thread not started {type(ex).__name__}: {ex}")
            return False


def call(fn):
    """Queue fn to run on the UI thread. Exceptions inside it are logged, not raised."""
    try:
        _q.put(fn)
    except Exception:
        pass


def root():
    return _root


def on_ui_thread():
    return _thread is not None and threading.current_thread() is _thread


def _run():
    global _root
    import tkinter as tk
    try:
        _root = tk.Tk()
        _root.withdraw()
        _root.title("Treadmill coach")
        _root.report_callback_exception = _callback_error
    except Exception as ex:
        _say(f"ui failed to start, no windows this run (recording carries on) {type(ex).__name__}: {ex}")
        return
    _stamp[0] = time.monotonic()
    _root.after(0, _beat)
    _root.after(0, _poll)
    while True:
        try:
            _root.mainloop()
            _say("ui loop ended")
            return
        except Exception as ex:
            _say(f"ui loop failed, restarting it (recording carries on) {type(ex).__name__}: {ex}\n"
                 + traceback.format_exc())
            time.sleep(1)


def _callback_error(exc, val, tb):
    _say(f"ui callback failed (ignored) {exc.__name__}: {val}\n" + "".join(traceback.format_tb(tb)))


def _beat():
    _stamp[0] = time.monotonic()
    _root.after(STAMP_MS, _beat)


def _poll():
    try:
        while True:
            fn = _q.get_nowait()
            try:
                fn()
            except Exception as ex:
                _say(f"ui call failed (ignored) {type(ex).__name__}: {ex}\n" + traceback.format_exc())
    except queue.Empty:
        pass
    _root.after(POLL_MS, _poll)


def _others():
    """Where every other thread is, plus the app in front (a long stall can sit inside Tk's
    own Windows code; this says what it was waiting on)."""
    import threading
    names = {t.ident: t.name for t in threading.enumerate()}
    lines = []
    for ident, frame in sys._current_frames().items():
        if _thread and ident == _thread.ident:
            continue
        top = traceback.extract_stack(frame)[-3:]
        lines.append(f"  [{names.get(ident, ident)}] " + " <- ".join(f"{os.path.basename(f.filename)}:{f.lineno} {f.name}" for f in reversed(top)))
    try:
        import ctypes
        from ctypes import wintypes
        u = ctypes.windll.user32
        hwnd = u.GetForegroundWindow()
        title = ctypes.create_unicode_buffer(200)
        u.GetWindowTextW(hwnd, title, 200)
        pid = wintypes.DWORD()
        u.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        hung = bool(u.IsHungAppWindow(hwnd))
        lines.append(f"  app in front: '{title.value}' (pid {pid.value}, {'NOT RESPONDING' if hung else 'responding'}, ours {pid.value == os.getpid()})")
    except Exception as ex:
        lines.append(f"  app in front: unknown ({type(ex).__name__})")
    return "other threads:\n" + "\n".join(lines)


def _watchdog():
    stalled_at = None
    last = time.monotonic()
    while True:
        time.sleep(STAMP_MS / 1000)
        try:
            now = time.monotonic()
            gap, last = now - last, now
            if _root is None:
                continue
            if gap > STALL_S + 1:
                # The watchdog itself didn't run: the laptop slept (Windows' monotonic clock
                # keeps counting through sleep) or something held the interpreter. Not a UI
                # stall; give the UI a fresh start.
                _say(f"ui watchdog paused {gap:.1f} s (laptop asleep, or the whole listener was held up)")
                stalled_at = None
                _stamp[0] = now
                continue
            age = now - _stamp[0]
            if age > STALL_S and stalled_at is None:
                stalled_at = _stamp[0]
                frame = sys._current_frames().get(_thread.ident) if _thread else None
                stack = "".join(traceback.format_stack(frame)) if frame else "(no stack for the ui thread)\n"
                _say(f"screen stalled {age:.1f} s; ui thread is at:\n{stack.rstrip()}\n{_others()}")
            elif age <= STALL_S and stalled_at is not None:
                _say(f"screen recovered after {_stamp[0] - stalled_at:.1f} s")
                stalled_at = None
        except Exception as ex:
            _say(f"ui watchdog error (ignored) {type(ex).__name__}: {ex}")
