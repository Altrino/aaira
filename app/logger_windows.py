"""The logger's screens: start panel, always-on-top checklist, and finish panel.

1. Start panel: a Start logging button on top (Enter works too), options below it. If
   checklist.json lists pre-start checks, they must be ticked first.
2. Checklist window: stays on top of iRacing (borderless or windowed mode), shows progress
   and one "Next" step. Optional Windows voice reads the step when it changes, which only
   happens as a lap ends, so never mid-corner. Its Focus Mode button lists your corners with
   small stats; pick one and the window drills only that corner (focus_mode.py).
3. Finish panel: opens on "Finish session" or when the window is closed. Shows the top 3
   time losses, checks the iRacing files, and asks for a short note per section.
"""

from __future__ import annotations

import json
import sys
import time
import tkinter as tk
from pathlib import Path


BG, FG, DIM, OK, TODO, ACCENT = "#151515", "#eeeeee", "#9a9a9a", "#4cc26b", "#e0a33a", "#5aa0ff"
# Checklist window colours by purpose: amber = warming up only; green = good or done (and faster);
# SLOW = time lost; white = what to do or read; grey = progress and labels; blue panel = experiment.
SLOW, EXP_BG = "#ff7a6b", "#1e3a6b"
RATE_MAX = 15      # Finish panel: rate at most the last 15 corner notes
EMPTY_PILL = "#6a6a6a"    # 3:1 against the dark background
FONT = ("Segoe UI", 11)
SMALL = ("Segoe UI", 9)
CHECK = dict(fg=FG, bg=BG, selectcolor=BG, activebackground=BG, activeforeground=FG, font=FONT,
             anchor="w", justify="left", highlightthickness=0, bd=0, wraplength=0)


def _label(parent, text, color=FG, bold=False, font=FONT, wrap=0, bg=BG):
    f = (font[0], font[1], "bold") if bold else font
    lbl = tk.Label(parent, text=text, fg=color, bg=bg, font=f, anchor="w", justify="left", wraplength=wrap)
    lbl.pack(fill="x", anchor="w")
    return lbl


def _pills_row(parent, text, n, of, color, note="", small=False):
    """'Clean laps  [pill][pill][ ][ ]  under 49.700 s': collected laps as pills, not fractions.
    Coloured pills = laps you have; grey = still needed. Past the target, extra pills fill in."""
    row = tk.Frame(parent, bg=BG)
    row.pack(fill="x", anchor="w", pady=1)
    font = SMALL if small else FONT
    tk.Label(row, text=text, fg=DIM, bg=BG, font=font).pack(side="left")      # label grey, pills carry the colour
    _pills(row, n, of, color, small).pack(side="left", padx=(8, 0))
    if note:
        tk.Label(row, text=note, fg=FG, bg=BG, font=font).pack(side="left", padx=(8, 0))


def _pills(parent, n, of, color, small=False):
    w, h, gap = (10, 8, 3) if small else (14, 10, 4)
    total = max(int(of), int(n))
    c = tk.Canvas(parent, width=total * (w + gap) + gap, height=h + 4, bg=BG, highlightthickness=0, bd=0)
    for i in range(total):
        x0, y0 = gap + i * (w + gap), 2
        fill = color if i < n else EMPTY_PILL
        c.create_rectangle(x0 + h / 2, y0, x0 + w - h / 2, y0 + h, fill=fill, outline=fill)
        c.create_oval(x0, y0, x0 + h, y0 + h, fill=fill, outline=fill)
        c.create_oval(x0 + w - h, y0, x0 + w, y0 + h, fill=fill, outline=fill)
    return c


# ---------------------------------------------------------------- voice

def speak(text: str) -> None:
    """Say text with Windows' built-in voice, without blocking. Does nothing off Windows."""
    import subprocess
    if sys.platform != "win32" or not text:
        return
    safe = text.replace("'", "''")
    cmd = ("Add-Type -AssemblyName System.Speech; "
           f"(New-Object System.Speech.Synthesis.SpeechSynthesizer).Speak('{safe}')")
    subprocess.Popen(["powershell", "-NoProfile", "-WindowStyle", "Hidden", "-Command", cmd],
                     creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))


# ---------------------------------------------------------------- 1. start panel

def start_screen(checklist: dict, defaults: dict | None = None) -> dict | None:
    """Options and pre-start checks. Returns the choices, or None if closed."""
    from tkinter import filedialog
    defaults = defaults or {}
    root = tk.Tk()
    root.title("Data logger: before you drive")
    root.configure(bg=BG, padx=14, pady=12)
    root.attributes("-topmost", True)
    out = tk.StringVar(value=defaults.get("out") or str(Path.cwd() / "laps"))
    track = tk.StringVar(value=defaults.get("track", ""))
    flags = {k: tk.IntVar(value=0) for k in ["voice", "experiments", "dynamic"]}
    result: dict = {}

    def row(label, var, pick=None, width=34):
        f = tk.Frame(root, bg=BG)
        f.pack(fill="x", pady=2)
        tk.Label(f, text=label, fg=FG, bg=BG, font=FONT, width=15, anchor="w").pack(side="left")
        tk.Entry(f, textvariable=var, width=width).pack(side="left", padx=4)
        if pick:
            tk.Button(f, text="…", command=pick).pack(side="left")

    start = tk.Button(root, text="Start logging", font=(FONT[0], 16, "bold"), state="disabled", bg="#1f6b35", fg="#ffffff",
                      activebackground="#2a8746", activeforeground="#ffffff", disabledforeground="#9a9a9a",
                      bd=0, padx=20, pady=8, highlightthickness=0)
    start.pack(fill="x", pady=(0, 2))
    status = _label(root, "", TODO, font=SMALL)

    _label(root, "Session", ACCENT, bold=True)
    row("Save laps to", out, lambda: out.set(filedialog.askdirectory() or out.get()))
    _label(root, "Each session gets its own folder in here, named track_car_date_time automatically.", DIM, font=SMALL)

    if checklist.get("prestart"):     # optional: one-time setup lives in the README
        _label(root, "\nBefore you drive (all required)", ACCENT, bold=True)
    checks = [tk.IntVar(value=0) for _ in checklist.get("prestart", [])]
    for text, var in zip(checklist.get("prestart", []), checks):
        tk.Checkbutton(root, text=text, variable=var, command=lambda: update(), **CHECK).pack(fill="x")

    _label(root, "\nOptions", ACCENT, bold=True)
    for key, text in [("voice", "Speak the next step out loud (only as a lap ends)"),
                      ("experiments", "Experiments: staged mistakes, announced a lap ahead with a heads-up (dev data)"),
                      ("dynamic", "Smaller files: straights at 10 Hz (not recommended)")]:
        tk.Checkbutton(root, text=text, variable=flags[key], **CHECK).pack(fill="x")


    def update():
        left = sum(1 for v in checks if not v.get())
        start.config(state="normal" if left == 0 else "disabled")
        status.config(text=f"{left} check(s) left before you can start." if left else "")

    def go():
        if not out.get().strip():
            out.set(str(Path.cwd() / "laps"))
        result.update(out=out.get().strip(), auto_name=True, track=track.get().strip(),
                      **{k: bool(v.get()) for k, v in flags.items()})
        root.destroy()

    start.config(command=go)
    root.bind("<Return>", lambda _e: start.invoke())     # invoke does nothing while disabled
    start.focus_set()
    update()
    root.mainloop()
    return result or None


# ---------------------------------------------------------------- 2. checklist window

class Overlay:
    def __init__(self, session, title: str, voice: bool = False):
        self.session, self.voice = session, voice
        self._spoken, self._last = "", None
        self.opened = time.time()
        self.root = tk.Tk()
        self.title = title
        self.root.title(title)
        self.root.attributes("-topmost", True)
        self.root.configure(bg=BG)
        self.root.geometry("+20+20")   # width follows the content: no wrapped lines
        self.root.protocol("WM_DELETE_WINDOW", self.finish)   # closing = finishing, never silent
        buttons = tk.Frame(self.root, bg=BG)
        buttons.pack(side="bottom", pady=6)
        self.picking = False               # the Focus Mode corner list is open
        self.focus_btn = tk.Button(buttons, text="Focus Mode", command=self.focus_clicked)
        self.focus_btn.pack(side="left", padx=4)
        self.warm_btn = tk.Button(buttons, text="Skip warm-up", command=self.session.skip_warm_up)   # gone once laps count
        self.reset_btn = tk.Button(buttons, text="Reset usual", command=self.reset_clicked)
        self.reset_btn.pack(side="left", padx=4)
        tk.Button(buttons, text="Finish session", command=self.finish).pack(side="left", padx=4)
        self.frame = tk.Frame(self.root, bg=BG, padx=10, pady=8)
        self.frame.pack(fill="both", expand=True)
        self.root.after(200, self.refresh)

    def refresh(self):
        state = self.session.state
        fm = self.session.focus_mode
        view = fm.view
        logging = self.session.logging
        need = fm.laps_needed() if self.picking else 0
        if self.session.warming_up and not self.warm_btn.winfo_manager():
            self.warm_btn.pack(side="left", padx=4, before=self.focus_btn)
        elif not self.session.warming_up and self.warm_btn.winfo_manager():
            self.warm_btn.pack_forget()
        key = json.dumps([state, view, logging, self.picking, need], sort_keys=True, default=str)
        if key != self._last:              # redraw only when something changed
            self._last = key
            self.root.title(f"{self.title}: {self.session.out.name}")
            for w in self.frame.winfo_children():
                w.destroy()
            self.focus_btn.config(text="Stop focus" if fm.on else "Back" if self.picking else "Focus Mode")
            # in Focus Mode the same button starts the hit count again (nothing to reset before the first try)
            self.reset_btn.config(text="Reset tally" if fm.on else "Reset usual",
                                  state="disabled" if fm.on and view.get("step") == "save" else "normal")
            _label(self.frame, "\u25cf LOGGING" if logging else "\u25cb Waiting for iRacing", FG if logging else DIM,
                   bold=True, font=SMALL)
            if self.picking or fm.on:      # one job at a time: nothing else in the window
                self._pick_corner(need) if self.picking else self._focus(view)
                self.root.after(200, self.refresh)
                return
            if state.get("phase"):         # big, so the state reads at a glance
                ph = state["phase"]
                _label(self.frame, ph, TODO if ph.startswith("WARM") else ACCENT if ph.startswith("EXPERIMENT") else OK,
                       bold=True, font=("Segoe UI", 16))
            # Staged mistakes: biggest things on screen, few words, on their own blue panel.
            if state.get("experiment"):    # the lap being driven
                box = tk.Frame(self.frame, bg=EXP_BG, padx=10, pady=6)
                box.pack(fill="x", pady=(4, 4))
                _label(box, "THIS LAP", "#bcd0f5", bold=True, bg=EXP_BG)
                _label(box, state["experiment"], FG, bold=True, font=("Segoe UI", 26), bg=EXP_BG)
                if state.get("cue"):
                    _label(box, state["cue"], OK, bold=True, font=("Segoe UI", 30), bg=EXP_BG)
                elif state.get("where"):
                    _label(box, state["where"], "#bcd0f5", font=SMALL, bg=EXP_BG)
            if state.get("experiment_next"):   # announced one lap ahead
                box = tk.Frame(self.frame, bg=EXP_BG, padx=10, pady=6)
                box.pack(fill="x", pady=(4, 4))
                _label(box, "NEXT LAP", "#bcd0f5", bold=True, bg=EXP_BG)
                _label(box, state["experiment_next"], FG, bold=True, font=("Segoe UI", 22), bg=EXP_BG)
                if state.get("where_next"):
                    _label(box, state["where_next"] + ". Rest of that lap normal.", "#bcd0f5", font=SMALL, bg=EXP_BG)
            # lap time and best: iRacing shows them already (still printed in the terminal)
            for it in state.get("items", []):
                # only what still needs doing (clean laps always): the rest is in the terminal
                if it["manual"] or (it["done"] and it["id"] != "clean_laps"):
                    continue
                color = OK if it["done"] else FG        # progress is neutral; green once reached
                if "count" in it:
                    _pills_row(self.frame, it["label"], *it["count"], color, it.get("note", ""))
                elif "counts" in it:
                    if not it["counts"]:
                        continue
                    _label(self.frame, it["label"], DIM)
                    grid = tk.Frame(self.frame, bg=BG)
                    grid.pack(fill="x", anchor="w")
                    for r, (name, n, of) in enumerate(it["counts"]):   # one row per section, pills lined up
                        c = OK if n >= of else FG
                        name = name.split("(", 1)[-1].rstrip(")")         # 'S1 (T1-T2)' -> 'T1-T2': turn numbers only
                        tk.Label(grid, text=name, fg=DIM, bg=BG, font=SMALL, anchor="w").grid(row=r, column=0, sticky="w", padx=(14, 0))
                        _pills(grid, n, of, c, small=True).grid(row=r, column=1, sticky="w", padx=(8, 0))
                else:
                    _label(self.frame, f"{it['label']}: {it['value']}", color)
            if state.get("next") and not state["next"].startswith("Keep driving normally"):   # only real actions
                _label(self.frame, "Next: " + state["next"], FG, bold=True)
            self._recap(state.get("recap"), state)
            if state.get("cue", "").endswith(" m") and state.get("experiment"):
                say = "Heads up: " + state["experiment"]       # spoken once, about 6 s before the corner
            elif state.get("experiment_next"):
                say = "Next lap: " + state["experiment_next"]
            else:
                say = state.get("experiment") or state.get("next", "")
            if (self.voice or say.startswith("Heads up")) and say and say != self._spoken:
                self._spoken = say
                speak(say)
        self.root.after(200, self.refresh)

    def _recap(self, recap, state=None):
        """One insight per lap, readable at a glance: the corner that lost most beyond normal
        with a clear pedal difference, and on the next lap a countdown bar to that corner.
        Everything else stays in the terminal."""
        state = state or {}
        if not recap:
            return
        tk.Frame(self.frame, bg="#444444", height=1).pack(fill="x", pady=(8, 4))
        if "need" in recap:            # waiting for enough clean laps: pills, no fractions
            _pills_row(self.frame, recap["title"], recap["have"], recap["need"], FG)
            return
        if "waiting" in recap:
            _label(self.frame, recap["waiting"], DIM, font=SMALL)
            return
        f = recap.get("focus")
        if not f:
            _label(self.frame, "Last lap: nothing clear to fix.", DIM)
            return
        _label(self.frame, "WORK ON", DIM, bold=True, font=SMALL)
        _label(self.frame, f"{f['corner']}  {f['d']:+.2f} s", SLOW, bold=True, font=("Segoe UI", 18))
        _label(self.frame, f["why"], FG, font=("Segoe UI", 14))
        if not getattr(self.session, "turns_confirmed", True):
            _label(self.frame, "Turn number not confirmed.", DIM, font=SMALL)
        left = state.get("focus_m")
        if left is not None:            # this lap, approaching that corner: a bar that empties
            self._countdown(left, state.get("focus_window") or 150)

    # ---- Focus Mode

    def focus_clicked(self):
        fm = self.session.focus_mode
        if fm.on:
            fm.stop()
        else:
            self.picking = not self.picking

    def _pick_corner(self, need):
        """Your corners, most time to gain first: the stats are there to inform the pick."""
        _label(self.frame, "PICK A CORNER", FG, bold=True, font=("Segoe UI", 16))
        if need:
            of = int(self.session.focus_mode.S["min_laps"])
            _pills_row(self.frame, "Laps needed first", of - need, of, FG)
            return
        rows = self.session.focus_mode.choices()
        if not rows:
            _label(self.frame, "No corners found yet. Drive one more lap.", DIM)
            return
        grid = tk.Frame(self.frame, bg=BG)
        grid.pack(fill="x", anchor="w", pady=(4, 0))
        for c, text in enumerate(["", "To gain", "Laps on target"]):
            tk.Label(grid, text=text, fg=DIM, bg=BG, font=SMALL, anchor="w").grid(row=0, column=c, sticky="w", padx=(0, 18))
        for i, r in enumerate(rows, 1):
            tk.Button(grid, text=r["corner"], font=(FONT[0], 12, "bold"), bg="#2b2b2b", fg=FG, activebackground="#3a3a3a",
                      activeforeground=FG, bd=0, highlightthickness=1, highlightbackground="#8a8a8a", width=10, pady=2,
                      command=lambda n=r["corner"]: self._picked(n)).grid(row=i, column=0, sticky="w", padx=(0, 18), pady=3)
            tk.Label(grid, text=f"{r['gain_s']:.2f} s", fg=FG, bg=BG, font=(FONT[0], 12, "bold")).grid(row=i, column=1, sticky="w")
            tk.Label(grid, text=f"{r['on_target']} of {r['laps']}", fg=FG, bg=BG, font=FONT).grid(row=i, column=2, sticky="w")
        _label(self.frame, "Target = average of your best 3. To gain = your typical lap minus that.", DIM, font=SMALL)
        if not getattr(self.session, "turns_confirmed", True):
            _label(self.frame, "Turn numbers not confirmed for this track.", ACCENT, font=SMALL)

    def _picked(self, corner):
        if self.session.focus_mode.start(corner):
            self.picking = False

    def _focus(self, v):
        """One corner, readable at a glance: what to do now, or how the last try went."""
        step, last = v["step"], v["last"]
        big = ("Segoe UI", 26)
        if step == "save":
            _label(self.frame, f"FOCUS {v['corner']}", ACCENT, bold=True, font=("Segoe UI", 16))
            _label(self.frame, "SAVE RESET POINT", FG, bold=True, font=("Segoe UI", 22))
            if v.get("left") is None:
                _label(self.frame, f"{v['before_m']} m before {v['corner']}. Then drive it and reset.", FG)
            else:
                self._countdown(v["left"], v.get("window") or 150, slow_now=False)
            return
        title = {"drill": f"FOCUS {v['corner']}", "prove": f"PROVE {v['corner']}: FULL LAPS", "done": f"{v['corner']} PROVED"}[step]
        _label(self.frame, title, OK if step == "done" else ACCENT, bold=True, font=("Segoe UI", 16))
        if last.get("diff_s") is not None:
            if last["hit"]:
                _label(self.frame, f"HIT  {last['diff_s']:+.2f} s", OK, bold=True, font=big)
            else:
                _label(self.frame, f"{last['diff_s']:+.2f} s", SLOW, bold=True, font=big)
                _label(self.frame, last["why"][:1].upper() + last["why"][1:], FG, font=("Segoe UI", 14))
        elif last.get("why"):
            _label(self.frame, last["why"], FG, font=("Segoe UI", 14))
        elif step == "drill":
            _label(self.frame, "DRIVE IT, THEN RESET", FG, bold=True, font=("Segoe UI", 22))
        elif step == "prove":
            _label(self.frame, f"HOLD IT IN {v['need']} OF {v['of']}", FG, bold=True, font=("Segoe UI", 22))
        row = tk.Frame(self.frame, bg=BG)
        row.pack(fill="x", anchor="w", pady=(4, 0))
        self._marks(row, v["pills"], v["of"]).pack(side="left")
        if step == "drill":
            tk.Label(row, text=f"{v['need']} of {v['of']} clears it", fg=DIM, bg=BG, font=SMALL).pack(side="left", padx=(10, 0))
        if step == "prove" and v.get("runup"):
            _label(self.frame, "Out-lap. Counts from the next lap.", FG)
        if v["warn"]:
            _label(self.frame, v["warn"], FG, bold=True)
        key = json.dumps([step, last, v["pills"]], default=str)
        if self.voice and last and key != self._spoken:      # as the corner ends, never in it
            self._spoken = key
            speak(f"{v['corner']} proved" if step == "done" else "Hit" if last.get("hit") else last.get("why") or "")

    @staticmethod
    def _marks(parent, results, of):
        """Last tries as boxes: green tick = hit, red cross = miss, grey = still to drive."""
        w, gap = 26, 6
        c = tk.Canvas(parent, width=of * (w + gap), height=w + 2, bg=BG, highlightthickness=0, bd=0)
        for i in range(of):
            x, y = i * (w + gap) + 1, 1
            hit = results[i] if i < len(results) else None
            c.create_rectangle(x, y, x + w, y + w, fill=OK if hit else BG, width=2,
                               outline=OK if hit else SLOW if hit is False else EMPTY_PILL)
            if hit:
                c.create_line(x + 6, y + 14, x + 11, y + 19, x + 20, y + 7, fill="#0b2412", width=3)
            elif hit is False:
                c.create_line(x + 8, y + 8, x + 18, y + 18, fill=SLOW, width=3)
                c.create_line(x + 18, y + 8, x + 8, y + 18, fill=SLOW, width=3)
        return c

    def _countdown(self, left, window, slow_now=True):
        """A bar that empties on the way to a point on track, then NOW."""
        at = SLOW if slow_now else OK
        row = tk.Frame(self.frame, bg=BG)
        row.pack(fill="x", anchor="w", pady=(4, 0))
        W, H = 260, 18
        c = tk.Canvas(row, width=W, height=H, bg=EMPTY_PILL, highlightthickness=0, bd=0)
        c.pack(side="left")
        c.create_rectangle(0, 0, W * min(left / max(int(window), 1), 1.0), H, fill=OK if left else at, outline="")
        tk.Label(row, text=f"IN {left} m" if left else "NOW", fg=OK if left else at, bg=BG,
                 font=("Segoe UI", 18, "bold")).pack(side="left", padx=(10, 0))

    def reset_usual(self):
        self.session.reset_norm()

    def reset_clicked(self):
        fm = self.session.focus_mode
        fm.reset_tally() if fm.on else self.reset_usual()

    def finish(self):
        self.root.withdraw()
        FinishPanel(self.root, self.session, self.opened)

    def run(self):
        self.root.mainloop()


# ---------------------------------------------------------------- 3. finish panel

def _recent_files(folder: Path, pattern: str, since: float) -> list[Path]:
    if not folder.exists():
        return []
    return sorted((p for p in folder.glob(pattern) if p.stat().st_mtime >= since - 60), key=lambda p: p.stat().st_mtime)


class FinishPanel:
    def __init__(self, root, session, since: float):
        self.root, self.session = root, session
        win = self.win = tk.Toplevel(root)
        win.title("Finish session")
        win.configure(bg=BG, padx=14, pady=12)
        win.attributes("-topmost", True)
        win.protocol("WM_DELETE_WINDOW", self.leave)

        _label(win, "Biggest time left vs your own best (typical lap minus best, per corner)", ACCENT, bold=True)
        self.top = session.summary()
        if not self.top:
            _label(win, "Not enough normal laps for a summary.", DIM)
        for i, r in enumerate(self.top, 1):
            _label(win, f"{i}. {r['section']}: {r['loss_s']:.2f} s ({r.get('size', '').replace('_', ' ')}). {r['why']}")

        self.ratings = {}
        notes = [(k, v) for k, v in session.insights.items() if v.get("why")][-RATE_MAX:]
        if notes:
            _label(win, "\nCorner notes you saw: useful or useless? (optional)", ACCENT, bold=True)
            grid = tk.Frame(win, bg=BG)
            grid.pack(fill="x", anchor="w")
            for r, (k, v) in enumerate(notes):
                lap = v["lap"].rsplit("_lap", 1)[-1]
                tk.Label(grid, text=f"Lap {lap}  {v['corner']} {v['d_s']:+.2f} s: {v['why']}", fg=FG, bg=BG, font=SMALL,
                         anchor="w").grid(row=r, column=0, sticky="w")
                var = tk.StringVar(value=v.get("rating") or "")
                for c, (val, txt, col) in enumerate([("useful", "Useful", "#1f6b35"), ("useless", "Useless", "#8a5a10")], 1):
                    tk.Radiobutton(grid, text=txt, value=val, variable=var, indicatoron=False, width=8, font=SMALL,
                                   bg="#2b2b2b", fg=FG, selectcolor=col, activebackground="#3a3a3a",
                                   bd=0, highlightthickness=0).grid(row=r, column=c, padx=(6 if c == 1 else 2, 0), pady=1)
                self.ratings[k] = var

        _label(win, "\nFiles (found automatically)", ACCENT, bold=True)
        self.since = since
        self.files = {"ibt": None, "replay": None, "gps": None}
        self.ibt_lbl = _label(win, "", TODO)
        self.gps_lbl = _label(win, "", DIM, font=SMALL)
        self.rpy_lbl = _label(win, "", TODO)
        self._close_ibt()
        self.root.after(1500, self.find_ibt)   # give iRacing a moment to finish writing the file

        _label(win, "\nYour notes (2 minutes): what you felt or tried. Write '-' if nothing.", ACCENT, bold=True)
        length = float(next(iter(session.laps.values()))["dist"].iloc[-1]) if session.laps else 0.0
        names = [session.section_label(*s[:3]) for s in session.sections(length)] if length else []
        self.notes = {}
        for name in names + ["Overall"]:
            f = tk.Frame(win, bg=BG)
            f.pack(fill="x", pady=1)
            tk.Label(f, text=name, fg=FG, bg=BG, font=SMALL, width=14, anchor="w").pack(side="left")
            var = tk.StringVar()
            var.trace_add("write", lambda *_: self.update())
            tk.Entry(f, textvariable=var, width=50).pack(side="left")
            self.notes[name] = var

        self.after_checks = []
        if session.cl.get("after"):
            _label(win, "\nBefore you leave", ACCENT, bold=True)
            for text in session.cl["after"]:
                v = tk.IntVar(value=0)
                tk.Checkbutton(win, text=text, variable=v, command=self.update, **CHECK).pack(fill="x")
                self.after_checks.append((text, v))

        self.status = _label(win, "", TODO, font=SMALL)
        self.save = tk.Button(win, text="Save and close", font=(FONT[0], 11, "bold"), command=self.done)
        self.save.pack(pady=(8, 0))
        self.update()
        self.find_replay()

    def _close_ibt(self):
        """Stop disk telemetry so iRacing finishes the .ibt file."""
        ir = getattr(self.session, "ir", None)
        if ir is not None:
            try:
                ir.telem_command(0)
            except Exception:
                pass

    def find_ibt(self, tries: int = 0):
        ir = Path.home() / "Documents" / "iRacing"
        ibt = _recent_files(ir / "telemetry", "*.ibt", self.since)
        if not ibt:
            self.ibt_lbl.config(text="○ No new .ibt in Documents\\iRacing\\telemetry. Laps are saved; only GPS (line) is missing.", fg=TODO)
            return
        self.files["ibt"] = ", ".join(p.name for p in ibt)      # a new file each time you re-enter the car
        self.ibt_lbl.config(text="✓ Telemetry file: " + ibt[-1].name + (f" and {len(ibt) - 1} more" if len(ibt) > 1 else ""), fg=OK)
        try:
            from add_gps_from_ibt import merge
            msg = merge(self.session.out, ibt)
        except PermissionError as e:       # iRacing still has the file open
            if tries < 24:                 # retry every 5 s for about 2 minutes
                self.gps_lbl.config(text="   Waiting for iRacing to release the .ibt (exit the car to the menu)...")
                self.root.after(5000, lambda: self.find_ibt(tries + 1))
                return
            msg = f"GPS not added ({e}). Close iRacing, then run app\\add_gps_from_ibt.py."
        except Exception as e:
            msg = f"GPS not added ({e}). Run add_gps_from_ibt.py later."
        self.files["gps"] = msg
        self.gps_lbl.config(text="   " + msg)

    def find_replay(self):
        """Checks every few seconds, so saving the replay after this opens still counts."""
        ir = Path.home() / "Documents" / "iRacing"
        rpy = _recent_files(ir / "replay", "*.rpy", self.since)
        if rpy:
            self.files["replay"] = rpy[-1].name
            self.rpy_lbl.config(text="✓ Replay: " + rpy[-1].name, fg=OK)
            for text, v in self.after_checks:
                if "replay" in text.lower():
                    v.set(1)
            self.update()
        else:
            self.rpy_lbl.config(text="○ No new replay yet. In iRacing: Replay > Save. This line updates by itself.", fg=TODO)
            self.root.after(3000, self.find_replay)

    def update(self):
        empty = [k for k, v in self.notes.items() if not v.get().strip()]
        unticked = [t for t, v in self.after_checks if not v.get()]
        ok = not empty and not unticked
        self.save.config(state="normal" if ok else "disabled")
        self.status.config(text="" if ok else f"{len(empty)} note(s) and {len(unticked)} check(s) left.")

    def _save_ratings(self):
        rated = {k: v.get() for k, v in self.ratings.items() if v.get()}
        if rated:
            self.session.rate_insights(rated)

    def done(self):
        self._save_ratings()
        self.session.save_notes({"notes": {k: v.get().strip() for k, v in self.notes.items()},
                                 "top_losses": self.top, "files": self.files,
                                 "after": {t: bool(v.get()) for t, v in self.after_checks}})
        self.root.destroy()

    def leave(self):
        from tkinter import messagebox
        if messagebox.askyesno("Leave without notes?", "Notes help labeling later. Leave without saving them?",
                               parent=self.win):
            self._save_ratings()
            self.session.save_notes({"notes": {}, "skipped": True, "top_losses": self.top, "files": self.files})
            self.root.destroy()
