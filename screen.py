"""Full-screen workout status.

A Toplevel on the listener's one Tk root (ui_root.py, its own thread). Every 250 ms it asks
the listener (the get_state function it is given) for the current screen (a key plus numbers)
and redraws; when the key changes it comes back full screen and on top, so the runner can see
from the belt that the laptop really is getting readings. Esc or a click hides it until the
next change. Never touches the treadmill.

Screens: checking (connected, no reading yet), ready (readings, belt still),
recording (with the heart strap on: the light coaching view -
pulsing heart in time with real beats, 5-s heart rate,
live alpha1, speed and incline, strap signal quality), nobeat (strap sent no beat for 3 s:
red, flashing, beeps), paused, saving, problem
(connected but no readings, flashes until it recovers), lost (a session or a
filing failed), hidden.
"""
import os, threading, time
import tkinter as tk

import ui_root

OFF_FLAG = os.path.join(os.path.dirname(os.path.abspath(__file__)), "screen-off.flag")

# key: (background, foreground, title, line, small, flash)
LOOK = {
    "checking":  ("#f1f5f9", "#334155", "Treadmill on", "Checking it's sending readings", "", False),
    # ready / choose: title, line and hint come from the listener (which workout START will run, how
    # to switch it); colours by workout (KIND_LOOK)
    "ready":     ("#dcfce7", "#14532d", "", "Press START", "", False),
    "choose":    ("#dcfce7", "#14532d", "", "", "", False),
    "recording": ("#dc2626", "#ffffff", "● Recording", "", "", False),
    "paused":    ("#fef3c7", "#78350f", "Paused", "Press GO to carry on, or switch off to save", "", False),
    "saving":    ("#dbeafe", "#1e3a8a", "Saving…", "Treadmill off. Saving your workout", "", False),
    "problem":   ("#111111", "#facc15", "⚠ NOT recording", "The treadmill is on but no readings are coming in",
                  "Switch the treadmill off, wait 5 seconds, switch it on. Still retrying by itself.", True),
    "nobeat":    ("#dc2626", "#ffffff", "No heartbeat", "Check the strap is wet and snug", "", True),
    "lost":      ("#111111", "#facc15", "⚠ Not saved", "", "Check the listener log", False),
}


KIND_LOOK = {"hiit": ("#fee2e2", "#7f1d1d"), "jog": ("#dcfce7", "#14532d"), "ramp": ("#ede9fe", "#4c1d95")}
BIG_KEYS = ("ready", "choose")   # these use the big fonts (read from the treadmill)

A1_LOOK = {  # alpha1 tile: background, text, label under it
    "green": ("#dcfce7", "#166534", None), "yellow": ("#fef9c3", "#854d0e", None),
    "red": ("#fee2e2", "#991b1b", None), "warming": ("#f3f4f6", "#6b7280", "warming up"),
    "poor": ("#f3f4f6", "#6b7280", "strap signal too noisy"), "none": ("#f3f4f6", "#6b7280", "waiting for 2 min of beats"),
}
DOT = {"green": "#16a34a", "amber": "#f59e0b", "red": "#dc2626", "none": "#9ca3af"}
def strap_banner(live):
    """A banner while the strap has lost beats in the last minute, so the runner can fix it and see it has
    stopped. Amber while the last lost beat is under 15 s ago, calm blue after. Short: the banner cuts off after about 50 characters."""
    n, ago = (live or {}).get("lost_60"), (live or {}).get("lost_s")
    if not n or ago is None:
        return None
    return {"text": f"Strap lost {n} beat{'' if n == 1 else 's'} in last min, last {int(ago)} s ago",
            "dir": "strap" if ago < 15 else "up"}


SIG_LOOK = {"good": ("#dcfce7", "#166534"), "fair": ("#fef3c7", "#92400e"), "poor": ("#fee2e2", "#991b1b")}
SIGNAL = {"green": "strap signal good", "amber": "strap signal fair", "red": "strap signal poor", "none": "strap signal"}


def beep(times=1):
    """A short beep from the laptop on its own thread; nothing if sound isn't available."""
    def run():
        try:
            import winsound
            for _ in range(times):
                winsound.Beep(1000, 180)
                time.sleep(0.12)
        except Exception:
            pass
    threading.Thread(target=run, daemon=True, name="beep").start()


class Screen:
    def __init__(self, get_state, log, pulses=None):
        """get_state() -> (key, info): info may hold stats [(value, label)...], line (overrides
        the default line) and, while recording with the strap on, live (strap.live_view) plus
        time / miles / mph / incline. pulses() -> heartbeats due since the last call."""
        self.get_state, self.log, self.pulses = get_state, log, pulses
        self.mode = None        # "box" (classic screens) or "live" (coaching view)
        self.beeped_at = 0.0
        self.shown_key = None   # key the window was last raised for
        self.hidden_for = None  # key the runner dismissed; stays hidden until the key changes
        self.layout = None      # which rows are packed; repacking every tick would flicker
        ui_root.start(log)
        ui_root.call(self._run)

    def _run(self):
        """On the UI thread: build the window. Its ticks then run off the shared root's loop."""
        try:
            self.root = r = tk.Toplevel(ui_root.root())
            r.withdraw()
            r.title("Treadmill")
            r.attributes("-fullscreen", True)
            r.attributes("-topmost", True)
            r.configure(cursor="hand2")
            w = r.winfo_screenwidth()
            px = lambda f: -max(10, int(w * f))  # negative = pixels, so it scales with the screen
            self.box = tk.Frame(r)
            self.box.place(relx=0.5, rely=0.5, anchor="center")
            self.title = tk.Label(self.box, font=("Segoe UI", px(0.085), "bold"))
            self.line = tk.Label(self.box, font=("Segoe UI", px(0.032), "bold"), wraplength=int(w * 0.85))
            self.stats = tk.Frame(self.box)
            self.cells = []
            for i in range(4):  # time, miles, mph or cal, heart rate from the strap
                v = tk.Label(self.stats, font=("Segoe UI", px(0.065), "bold"))
                l = tk.Label(self.stats, font=("Segoe UI", px(0.018)))
                v.grid(row=0, column=i, padx=int(w * 0.025))
                l.grid(row=1, column=i)
                self.cells.append((v, l))
            self.small = tk.Label(self.box, font=("Segoe UI", px(0.024)), wraplength=int(w * 0.8))
            self.fonts = {"std": (("Segoe UI", px(0.085), "bold"), ("Segoe UI", px(0.032), "bold"), ("Segoe UI", px(0.024))),
                          "big": (("Segoe UI", px(0.15), "bold"), ("Segoe UI", px(0.06), "bold"),
                                  ("Segoe UI", px(0.038), "bold"))}
            self.font_set = "std"
            self.hint = tk.Label(r, text="Esc or click to hide", font=("Segoe UI", px(0.014)))
            self.hint.place(relx=0.985, rely=0.975, anchor="se")
            for wdg in (r, self.box, self.title, self.line, self.stats, self.small, self.hint):
                wdg.bind("<Button-1>", self._dismiss)
            for v, l in self.cells:
                v.bind("<Button-1>", self._dismiss)
                l.bind("<Button-1>", self._dismiss)
            r.bind("<Escape>", self._dismiss)
            self._build_live(r, w, px)
            self._tick()
            self._pulse_tick()
        except Exception as ex:  # the screen is a nicety: never take the listener down
            import traceback
            self.log(f"screen failed (recording carries on) {type(ex).__name__}: {ex}\n" + traceback.format_exc())

    def _build_live(self, r, w, px):
        """The coaching view: phase,
        what's next and the clock; the timeline; four short cards (heart with its bar, TARGET,
        speed, alpha1 (newest 2-min window, the coach's 5-min average under it); no captions); and one graph of the last 10 minutes: heart,
        target, and each alpha1 reading as the heart rate it asks for. Readable across the room:
        no text under 2.8% of the screen width."""
        F = lambda f, bold=True: ("Segoe UI", px(f), "bold") if bold else ("Segoe UI", px(f))
        WHITE, TILE, EDGE = "#ffffff", "#f9fafb", "#e5e7eb"
        pad = int(w * 0.018)
        self.lw = w
        self.live = L = tk.Frame(r, bg=WHITE)
        L.grid_columnconfigure(0, weight=1)
        L.grid_rowconfigure(4, weight=1)
        top = tk.Frame(L, bg=WHITE)
        top.grid(row=0, column=0, sticky="ew", padx=pad, pady=(int(pad * 0.7), 0))
        self.l_phase = tk.Label(top, font=F(0.048), padx=int(w * 0.014), pady=0)
        self.l_phase.pack(side="left")
        self.l_next = tk.Label(top, bg=WHITE, fg="#111827", font=F(0.036), justify="left", wraplength=int(w * 0.5))
        self.l_next.pack(side="left", padx=(int(w * 0.016), 0))
        self.l_clock = tk.Label(top, bg=WHITE, fg="#111827", font=F(0.054), pady=0)
        self.l_clock.pack(side="right")
        import tkinter.font as tkfont
        self.tl_font = tkfont.Font(family="Segoe UI", size=-int(w * 0.028), weight="bold")
        self.c_tl = tk.Canvas(L, height=int(w * 0.04), bg=WHITE, highlightthickness=0)
        self.c_tl.grid(row=1, column=0, sticky="ew", padx=pad, pady=(int(pad * 0.5), 0))
        self.l_banner = tk.Label(L, font=F(0.04), fg=WHITE, anchor="w", padx=int(w * 0.014))
        self.banner_on = None
        tiles = tk.Frame(L, bg=WHITE, height=int(w * 0.18))
        tiles.grid(row=3, column=0, sticky="ew", padx=pad, pady=(int(pad * 0.6), 0))
        tiles.grid_propagate(False)
        tiles.grid_rowconfigure(0, weight=1)
        for i, wt in enumerate((12, 10, 9, 9)):   # heart wider for the signal
            tiles.grid_columnconfigure(i, weight=wt, uniform="t")

        def tile(col, bg=TILE):
            t = tk.Frame(tiles, bg=bg, highlightthickness=max(2, int(w * 0.003)), highlightbackground=EDGE)
            t.grid(row=0, column=col, sticky="nsew", padx=(0 if col == 0 else int(w * 0.005), 0 if col == 3 else int(w * 0.005)))
            inner = tk.Frame(t, bg=bg)
            inner.place(relx=0.07, rely=0.5, anchor="w", relwidth=0.88)
            return t, inner

        lab = lambda p, text, bg=TILE: tk.Label(p, text=text, bg=bg, fg="#374151", font=F(0.028), anchor="w", pady=0)
        # heart: the heart sits in a fixed-size box, so its beat never moves the number
        self.t_heart, h = tile(0)
        hl = tk.Frame(h, bg=TILE)
        hl.pack(fill="x")
        lab(hl, "HEART").pack(side="left")
        # strap signal strength beside it: beat height from the raw ECG, good / fair / poor
        self.l_sig = tk.Label(hl, font=F(0.028), padx=int(w * 0.006), pady=0)
        self.sig_on = False
        row = tk.Frame(h, bg=TILE)
        row.pack(anchor="w")
        hb = tk.Frame(row, bg=TILE, width=int(w * 0.05), height=int(w * 0.05))
        hb.pack_propagate(False)
        hb.pack(side="left", padx=(0, int(w * 0.004)))
        self.heart_sizes = (F(0.036), F(0.047))
        self.l_heart = tk.Label(hb, text="♥", fg="#dc2626", bg=TILE, font=self.heart_sizes[0])
        self.l_heart.pack(expand=True)
        self.l_hr = tk.Label(row, bg=TILE, fg="#111827", font=F(0.08), pady=0)
        self.l_hr.pack(side="left")
        self.c_hr = tk.Canvas(h, height=int(w * 0.024), bg=TILE, highlightthickness=0)
        self.c_hr.pack(fill="x", pady=(int(w * 0.003), 0))
        # target: the key number, so the biggest
        TG = "#f0fdf4"
        self.t_target, g = tile(1, TG)
        self.l_tg_lab = lab(g, "TARGET", TG)
        self.l_tg_lab.pack(anchor="w")
        self.l_tg = tk.Label(g, bg=TG, fg="#166534", font=F(0.095), pady=0, anchor="w")
        self.l_tg.pack(anchor="w")
        # speed: a caption only when the coach isn't driving
        self.t_speed, s = tile(2)
        lab(s, "SPEED").pack(anchor="w")
        row = tk.Frame(s, bg=TILE)
        row.pack(anchor="w")
        self.l_mph = tk.Label(row, bg=TILE, fg="#111827", font=F(0.075), pady=0)
        self.l_mph.pack(side="left")
        tk.Label(row, text="mph", bg=TILE, fg="#4b5563", font=F(0.03)).pack(side="left", anchor="s", pady=(0, int(w * 0.008)))
        self.l_mph_sub = tk.Label(s, bg=TILE, fg="#111827", font=F(0.028), anchor="w", pady=0)
        self.mph_sub_on = False
        # alpha1: the big number is the newest
        # 2-minute window exactly as strap_stress.dfa_at computes it, a new one every 5 s; under it, smaller, the
        # 5-min average the coach steers on. The colour follows the 5-min average, so it doesn't flash every 5 s.
        self.t_a1, a = tile(3)
        lab(a, "ALPHA1").pack(anchor="w")
        self.l_a1 = tk.Label(a, bg=TILE, font=F(0.075), anchor="w", pady=0)
        self.l_a1.pack(anchor="w")
        self.l_a1_sub = tk.Label(a, bg=TILE, fg="#374151", font=F(0.028), anchor="w", pady=0)
        self.l_a1_sub.pack(anchor="w")
        self.a1_font = tkfont.Font(family="Segoe UI", size=-int(w * 0.028), weight="bold")
        self.a1_room = w * (9 / 40) * 0.96 * 0.86
        # the graph: last 10 minutes, fills the rest of the screen
        self.c_graph = tk.Canvas(L, bg=WHITE, highlightthickness=0)
        self.c_graph.grid(row=4, column=0, sticky="nsew", padx=pad, pady=(int(pad * 0.5), int(pad * 0.6)))
        self.graph_font = tkfont.Font(family="Segoe UI", size=-int(w * 0.03), weight="bold")
        self.graph_drawn = (None, 0.0)
        # countdown before any big speed change and every incline change
        self.cd = tk.Frame(L, bg="#fff7ed", highlightthickness=max(4, int(w * 0.007)), highlightbackground="#ea580c")
        self.l_cd_text = tk.Label(self.cd, bg="#fff7ed", fg="#9a3412", font=F(0.07), justify="center")
        self.l_cd_text.pack(expand=True, pady=(int(w * 0.01), 0))
        self.l_cd_n = tk.Label(self.cd, bg="#fff7ed", fg="#9a3412", font=F(0.15), pady=0)
        self.l_cd_n.pack(expand=True)
        tk.Label(self.cd, text="Any speed or incline key takes over", bg="#fff7ed", fg="#7c2d12",
                 font=F(0.034)).pack(expand=True, pady=(0, int(w * 0.01)))
        self.cd_shown = None

        def bind_all(wdg):
            wdg.bind("<Button-1>", self._dismiss)
            for c in wdg.winfo_children():
                bind_all(c)
        bind_all(L)

    PHASE = {"warmup": ("WARM-UP", "#fde68a", "#78350f"), "steady": ("STEADY", "#bbf7d0", "#14532d"),
             "climb": ("CLIMB", "#c7d2fe", "#312e81"), "flat": ("FLAT", "#bbf7d0", "#14532d"),
             "steps": ("SPEED STEPS", "#fed7aa", "#7c2d12"),
             "done": ("DONE", "#e5e7eb", "#374151"), None: ("STARTING", "#e5e7eb", "#374151"),
             # HIIT: its warm-up has three internal parts
             "easy": ("WARM-UP", "#fde68a", "#78350f"), "pickup": ("WARM-UP", "#fde68a", "#78350f"),
             "interval": ("INTERVAL", "#fecaca", "#991b1b"), "recovery": ("RECOVERY", "#e5e7eb", "#374151"),
             "cooldown": ("COOL-DOWN", "#bfdbfe", "#1e3a8a"),
             "ramp": ("MAX TEST", "#ddd6fe", "#4c1d95"), "ended": ("TEST OVER", "#e5e7eb", "#374151")}
    SEG = {"Warm": ("#fde68a", "#78350f"), "Steps": ("#fed7aa", "#7c2d12"), "Hold": ("#fed7aa", "#7c2d12"), "Steady": ("#bbf7d0", "#14532d"), "Climb": ("#c7d2fe", "#312e81"),
           "Flat": ("#bbf7d0", "#14532d"), "Int": ("#fecaca", "#991b1b"), "Rec": ("#e5e7eb", "#374151"),
           "Cool": ("#bfdbfe", "#1e3a8a")}
    MANUAL = {"manual": "You have it", "guidance": "You set speed", "done": "Coaching off"}
    HEART, TARGET, A1DOT, A1DOT_LIGHT = "#2a78d6", "#eb6834", "#7c3aed", "#c4b5fd"   # dots: "alpha1 asks"

    def _fit_a1_sub(self, sm):
        """The line under alpha1: the longest wording that fits the tile (no text under 2.8% of the width)."""
        if sm is None:
            options = ("coach uses it after warm-up", "used after warm-up", "not used yet")
        else:
            options = (f"coach steers on {sm:.2f} (5-min average)", f"steers on {sm:.2f} (5-min avg)",
                       f"coach steers on {sm:.2f}", f"steers on {sm:.2f}", f"5-min avg {sm:.2f}", f"coach {sm:.2f}")
        for text in options:
            if self.a1_font.measure(text) <= self.a1_room:
                return text
        return options[-1]

    def _bar(self, cv, lo, hi, zones, value):
        """A horizontal band: zones [(upto, colour)...] over lo..hi and a black marker at value."""
        cv.update_idletasks()
        W, H = max(cv.winfo_width(), 10), max(cv.winfo_height(), 10)
        cv.delete("all")
        y0, y1, x = H * 0.2, H * 0.8, 0
        for upto, col in zones:
            x1 = W * (min(max(upto, lo), hi) - lo) / (hi - lo)
            cv.create_rectangle(x, y0, x1, y1, fill=col, width=0)
            x = x1
        if value is not None:
            mx = W * (min(max(value, lo), hi) - lo) / (hi - lo)
            mw = max(4, self.lw * 0.004)
            cv.create_rectangle(mx - mw, 0, mx + mw, H, fill="#111111", width=0)

    def _draw_timeline(self, co):
        cv = self.c_tl
        cv.update_idletasks()
        W, H = max(cv.winfo_width(), 10), max(cv.winfo_height(), 10)
        cv.delete("all")
        total = co.get("total_s") or 1800
        for name, a, b in co.get("timeline") or []:
            bg, fg = next((v for k, v in self.SEG.items() if name.startswith(k)), ("#e5e7eb", "#374151"))
            x0, x1 = W * a / total, W * min(b, total) / total
            cv.create_rectangle(x0, 0, x1, H, fill=bg, width=0)
            font = ("Segoe UI", -int(self.lw * 0.028), "bold")
            for label in (name, name.split("-")[0].split(" ")[0]):   # "Warm-up" -> "Warm" when narrow
                if self.tl_font.measure(label) + self.lw * 0.016 < x1 - x0:
                    cv.create_text(x0 + self.lw * 0.008, H / 2, text=label, anchor="w", fill=fg, font=font)
                    break
        x = W * min(co.get("clock_s", 0), total) / total
        cv.create_rectangle(x - self.lw * 0.0035, 0, x + self.lw * 0.0035, H, fill="#111111", width=0)

    def _draw_graph(self, graph):
        """Last 10 minutes: heart, target, alpha1 readings as the heart rate they ask for. Redrawn
        at most every 1.5 s, or when a new point arrives."""
        key = (len(graph), graph[-1] if graph else None)
        if key == self.graph_drawn[0] and time.time() - self.graph_drawn[1] < 1.5:
            return
        self.graph_drawn = (key, time.time())
        cv = self.c_graph
        W, H = max(cv.winfo_width(), 50), max(cv.winfo_height(), 50)
        cv.delete("all")
        if not graph:
            return
        lab_w = self.graph_font.measure("alpha1 asks") + self.lw * 0.02
        x_end = graph[-1][0]
        x_start = max(0, x_end - 600)
        span = max(600, x_end - x_start)
        X = lambda s: (W - lab_w) * (s - x_start) / span
        lines = [v for p in graph for v in (p[1], p[2]) if v]
        if not lines:
            return
        lo, hi = min(lines), max(lines)
        dots = [p for p in graph if p[3] is not None and lo - 25 <= p[3] <= hi + 25]
        allv = lines + [p[3] for p in dots]
        lo, hi = min(allv) - 2, max(allv) + 2
        if hi - lo < 12:
            mid = (hi + lo) / 2
            lo, hi = mid - 6, mid + 6
        fh = self.graph_font.metrics("linespace")
        top, bot = fh * 0.5, H - fh * 0.5
        Y = lambda v: bot - (bot - top) * (v - lo) / (hi - lo)
        r = max(3, self.lw * 0.0045)
        for p in dots:   # every alpha1 reading; one whose heart rate moved a lot counts less: smaller, paler
            wt = p[4] if len(p) > 4 and p[4] is not None else 1.0
            rr = r * (0.6 + 0.5 * wt)
            cv.create_oval(X(p[0]) - rr, Y(p[3]) - rr, X(p[0]) + rr, Y(p[3]) + rr,
                           fill=self.A1DOT if wt >= 0.5 else self.A1DOT_LIGHT, width=0)

        def line(idx, color, width):
            run = []
            for p in graph:
                if p[idx]:
                    run += [X(p[0]), Y(p[idx])]
                elif len(run) >= 4:
                    cv.create_line(*run, fill=color, width=width, joinstyle="round", capstyle="round")
                    run = []
                else:
                    run = []
            if len(run) >= 4:
                cv.create_line(*run, fill=color, width=width, joinstyle="round", capstyle="round")
        line(2, self.TARGET, max(4, self.lw * 0.006))
        line(1, self.HEART, max(4, self.lw * 0.005))
        # direct labels at the right ends, pushed apart so they never overlap
        last = lambda idx: next((p[idx] for p in reversed(graph) if p[idx]), None)
        recent = [p[3] for p in dots[-6:]]
        labels = [(Y(v), t, c) for v, t, c in ((last(1), "heart", self.HEART), (last(2), "target", "#c2410c"),
                                                 (sum(recent) / len(recent) if recent else None, "alpha1 asks", "#6d28d9"))
                  if v is not None]
        labels.sort()
        ys = [y for y, _, _ in labels]
        for i in range(1, len(ys)):
            ys[i] = max(ys[i], ys[i - 1] + fh)
        if ys and ys[-1] > H - fh / 2:
            shift = ys[-1] - (H - fh / 2)
            ys = [y - shift for y in ys]
        for i in range(len(ys)):
            ys[i] = max(ys[i], fh / 2 + i * fh)
        for (y0, text, color), y in zip(labels, ys):
            cv.create_text(W - lab_w + self.lw * 0.012, y, text=text, anchor="w", fill=color, font=self.graph_font)

    def _draw_live(self, info):
        v = info.get("live") or {}
        co = info.get("coach") or {}
        mm = lambda s: f"{int(s) // 60}:{int(s) % 60:02d}"
        phase = co.get("phase")
        mode = co.get("mode")
        word, pbg, pfg = self.PHASE.get(phase, self.PHASE[None])
        word = co.get("phase_word") or word   # one-shot tests: "STEADY HOLD", "CLIMB TEST"
        hiit = co.get("kind") == "hiit"
        if hiit and phase == "interval":
            word = f"INTERVAL {co.get('interval')} of {co.get('intervals')}"
        self.l_phase.configure(text=word, bg=pbg, fg=pfg)
        self.l_next.configure(text=co.get("next", "Coach starts in a moment"))
        self.l_clock.configure(text=mm(co["clock_s"]) if co else info.get("time", ""))
        self._draw_timeline(co)
        sig = v.get("sig")
        if sig:
            bg, fg = SIG_LOOK[sig["level"]]
            self.l_sig.configure(text=f"{sig['uv']} {sig['level']}", bg=bg, fg=fg)
        if bool(sig) != self.sig_on:
            self.sig_on = bool(sig)
            if sig:
                self.l_sig.pack(side="right")
            else:
                self.l_sig.pack_forget()
        b = co.get("banner") or strap_banner(v)
        if b:
            self.l_banner.configure(text=b["text"], bg={"down": "#dc2626", "claude": "#6d28d9", "strap": "#b45309"}.get(b["dir"], "#2563eb"))
        if bool(b) != self.banner_on:
            self.banner_on = bool(b)
            if b:
                self.l_banner.grid(row=2, column=0, sticky="ew", padx=int(self.lw * 0.018), pady=(int(self.lw * 0.008), 0))
            else:
                self.l_banner.grid_remove()
        # heart, with its bar against the target (no caption)
        hr = v.get("hr")
        self.l_hr.configure(text=str(hr) if hr else "–")
        if hiit:   # in a recovery the card shows the heart rate the next interval waits for
            tgt = co.get("easy_target") if phase == "recovery" else co.get("target_hr")
        else:
            tgt = co.get("warm_end_hr") if phase == "warmup" else co.get("target_hr")
        if tgt and hr:
            self._bar(self.c_hr, tgt - 15, tgt + 15, [(tgt - 2, "#bfdbfe"), (tgt + 2, "#86efac"), (tgt + 15, "#fecaca")], hr)
        else:
            self.c_hr.delete("all")
        # target
        self.l_tg_lab.configure(text="NEXT AT" if hiit and phase == "recovery" else
                                "WARM-UP TO" if phase == "warmup" and not hiit and co.get("kind") != "ramp" else "TARGET")
        self.l_tg.configure(text=str(tgt) if tgt else "–")
        # speed: a caption only when the coach isn't driving
        self.l_mph.configure(text=info.get("mph", "–"))
        ms = ""
        if mode == "guidance" and co.get("target_mph") is not None:
            try:
                d = round(co["target_mph"] - float(info["mph"]), 1)
            except (ValueError, KeyError):
                d = 0
            ms = (f"▲ press {co['target_mph']:.1f}" if d > 0 else f"▼ press {co['target_mph']:.1f}" if d < 0
                  else "✓ right")
        elif mode in self.MANUAL:
            ms = self.MANUAL[mode]
        self.l_mph_sub.configure(text=ms)
        if bool(ms) != self.mph_sub_on:
            self.mph_sub_on = bool(ms)
            if ms:
                self.l_mph_sub.pack(anchor="w")
            else:
                self.l_mph_sub.pack_forget()
        # alpha1: the newest 2-min window (new every 5 s), coloured by the 5-min average the coach steers on
        # (green near the aim, blue easier, red harder), grey before the coach uses alpha1 (warm-up)
        aim = co.get("a1_target", 0.85)
        sm = co.get("a1_smooth")
        raw = co.get("a1_raw") if co.get("a1_raw") is not None else (v.get("a1") if v else None)
        if raw is not None and sm is not None:
            fg = "#15803d" if abs(sm - aim) <= 0.07 else "#2563eb" if sm > aim else "#b91c1c"
            self.l_a1.configure(text=f"{raw:.2f}", fg=fg)
            self.l_a1_sub.configure(text=self._fit_a1_sub(sm), fg="#374151")
        elif raw is not None:
            self.l_a1.configure(text=f"{raw:.2f}", fg="#9ca3af")
            self.l_a1_sub.configure(text="" if co.get("kind") == "ramp" else self._fit_a1_sub(None), fg="#6b7280")
        else:
            self.l_a1.configure(text="–", fg="#6b7280")
            self.l_a1_sub.configure(text="")
        self._draw_graph(co.get("graph") or [])
        # countdown overlay
        cd = co.get("countdown")
        if cd:   # the beeps come from the listener's coach thread, whatever the screen shows
            self.l_cd_text.configure(text=cd["text"])
            self.l_cd_n.configure(text=str(cd["n"]))
            if self.cd_shown is None:
                self.cd.place(relx=0.04, rely=0.06, relwidth=0.92, relheight=0.88)
                self.cd.lift()
            self.cd_shown = cd["n"]
        elif self.cd_shown is not None:
            self.cd_shown = None
            self.cd.place_forget()

    def _pulse_tick(self):
        try:
            if self.pulses and self.mode == "live" and self.pulses():
                self.l_heart.configure(font=self.heart_sizes[1])
                self.root.after(140, lambda: self.l_heart.configure(font=self.heart_sizes[0]))
            elif self.pulses and self.mode != "live":
                self.pulses()  # drain, so the heart doesn't burst when the view comes back
        except Exception as ex:
            self.log(f"screen pulse failed (ignored) {type(ex).__name__}: {ex}")
            return
        self.root.after(40, self._pulse_tick)

    def _dismiss(self, _e=None):
        self.hidden_for = self.shown_key
        self.root.withdraw()

    def _tick(self):
        try:
            if os.path.exists(OFF_FLAG):   # a console test owns the screen: stay hidden
                if self.shown_key != "off":
                    self.root.withdraw()
                    self.shown_key = "off"
                self.root.after(250, self._tick)
                return
            self._draw()
        except Exception as ex:
            self.log(f"screen draw failed (ignored) {type(ex).__name__}: {ex}")
        self.root.after(250, self._tick)

    def _draw(self):
        key, info = self.get_state()
        mode = "live" if key == "recording" and (info.get("live") or info.get("coach")) else "box"
        if mode != self.mode:
            self.mode = mode
            if mode == "live":
                self.box.place_forget()
                self.root.configure(bg="#ffffff")
                self.live.place(relx=0, rely=0, relwidth=1, relheight=1)
            else:
                self.live.place_forget()
                self.box.place(relx=0.5, rely=0.5, anchor="center")
        if key == "nobeat":
            info = dict(info, stats=[], line=f"Check the strap is wet and snug · {info['mph']} mph")
            cd = (info.get("coach") or {}).get("countdown")
            if cd:
                info["line"] = f"{cd['text']} in {cd['n']}"
            if time.time() - self.beeped_at >= 3:   # at the warning, then every 3 s while it lasts
                self.beeped_at = time.time()
                beep(2)
        if mode == "live":
            self._draw_live(info)
            self._raise(key)
            return
        if key == "hidden":
            if self.shown_key not in (None, "hidden"):
                self.root.withdraw()
            self.shown_key, self.hidden_for = "hidden", None
            return
        bg, fg, title, line, small, flash = LOOK[key]
        if key == "ready":
            bg, fg = KIND_LOOK.get(info.get("kind"), (bg, fg))
            title, small = info.get("workout", ""), info.get("hint", "")
        elif key == "choose":
            ch = info.get("choose") or {}
            bg, fg = KIND_LOOK.get(ch.get("kind"), (bg, fg))
            title, line, small = ch.get("name", ""), ch.get("line", ""), ch.get("hint", "")
        want = "big" if key in BIG_KEYS else "std"
        if want != self.font_set:
            self.font_set = want
            for wdg, font in zip((self.title, self.line, self.small), self.fonts[want]):
                wdg.configure(font=font)
        if flash and int(time.time() / 0.7) % 2:
            bg, fg = fg, bg
        line = info.get("line", line)
        if key == "checking":
            line += "." * (1 + int(time.time() * 2) % 3)
        stats = info.get("stats") or []
        for wdg in (self.root, self.box, self.stats, self.title, self.line, self.small, self.hint,
                    *[c for cell in self.cells for c in cell]):
            wdg.configure(bg=bg)
        for wdg in (self.title, self.line, self.small, self.hint, *[c for cell in self.cells for c in cell]):
            wdg.configure(fg=fg)
        if key == "nobeat":
            title = f"No heartbeat for {info['live']['nobeat_s']} s"
        if key == "recording" and int(time.time() * 2) % 2:
            title = "○ Recording"  # the dot blinks
        self.title.configure(text=title)
        self.line.configure(text=line)
        self.small.configure(text=small)
        for i, (v, l) in enumerate(self.cells):
            val, lab = stats[i] if i < len(stats) else ("", "")
            v.configure(text=val)
            l.configure(text=lab.upper())
        layout = (len(stats), bool(line), bool(small))
        if layout != self.layout:
            self.layout = layout
            for wdg in (self.title, self.stats, self.line, self.small):
                wdg.pack_forget()
            self.title.pack(pady=(0, 10))
            if stats:
                for i, (v, l) in enumerate(self.cells):  # unused cells take no room
                    if i < len(stats):
                        v.grid(); l.grid()
                    else:
                        v.grid_remove(); l.grid_remove()
                self.stats.pack(pady=10)
            if line:
                self.line.pack(pady=6)
            if small:
                self.small.pack(pady=6)
        self._raise(key)

    def _raise(self, key):
        """Back to full screen and on top when the screen changes, unless the runner hid this one."""
        if key != self.shown_key:
            self.shown_key = key
            if key != self.hidden_for:
                self.hidden_for = None
                # No focus_force (the screen once froze for over a minute, stuck inside Tk's own
                # Windows code). Taking focus makes Tk attach to whatever app is in front; if that
                # app is busy, the screen waits on it. Topmost is set once at start; showing it is enough.
                t0 = time.time()
                if self.root.state() == "withdrawn":
                    self.root.deiconify()
                self.root.lift()
                took = time.time() - t0
                if took > 0.3:
                    self.log(f"screen: showing it took {took:.1f} s (key {key})")
