"""Data acquisition logger: records iRacing laps live and tells you, between laps,
what data the project still needs.

    python app/record_laps.py          (or double-click the .exe): start screen with all options
    python app/record_laps.py --out laps\\spa_s1 --track tracks\\spa.json --voice
    python app/record_laps.py --out laps\\daytona_s1                      (no track file yet)
    python app/record_laps.py --out laps\\spa_s2 --track tracks\\spa.json --experiments

What it does
  - Saves every finished lap in the kit's format (+ lap_context.json for fuel, tires, temps).
    Out-laps, pit laps and half laps are skipped.
  - After each lap prints a short report: lap time, clean laps so far, noise per complex,
    how many corner runs actually lost time, and whether conditions are drifting.
  - Advice is about DATA (what to collect next), not driving coaching.
  - --experiments: once the baseline is solid, suggests one deliberate change every 2nd
    lap (e.g. brake 10 m early at a named corner) and logs it to experiments.json.
    Those laps are labeled by design and go in the dev set. Off by default so normal
    laps stay normal.
  - --dynamic: full detail in corners, 10 Hz on straights.

Without --track, the lap is split into 10 equal sectors instead of complexes.
Make a track file afterwards with suggest_corners.py.

  - Active resets: the recording is cut at every reset. Each stretch with a whole corner in
    it is kept as <session>_tryNN.csv (listed in tries.json), apart from the laps, so tries
    never count as laps or reach the label sheets. Focus Mode (focus_mode.py) uses them to
    drill one corner.

Also writes replay_index.json, so each corner can be found in the saved iRacing replay
(see jump_to_replay.py). Save the replay when you finish driving.

Build a Windows .exe (on the Windows PC):
    pip install pyirsdk pandas numpy pyinstaller
    pyinstaller --onefile record_laps.py          -> dist\\record_laps.exe
    Put checklist.json next to the .exe.
"""

from __future__ import annotations

import argparse
import csv
import json
import math
import queue
import random
import re
import sys
import threading
import time
import traceback
from pathlib import Path

import numpy as np
import pandas as pd

from focus_mode import FocusMode, after_line, is_jump
from share_activity import after_session
from lap_tools import lift_input, normal_spread, variance_settings, staged_done, reset_jumps, too_fast, corner_features, off_stretches, spoiled, clean_times, offtrack_events, load_track, resample_by_distance, segment, segment_time

G = 9.80665
RAD2DEG = 180 / math.pi

CHANNELS = {   # iRacing variable -> (our column, scale), same as import_laps.py
    "SessionTime": ("t_abs", 1.0), "LapDist": ("dist", 1.0), "Speed": ("speed", 3.6),
    "Brake": ("brake", 1.0), "Throttle": ("throttle", 1.0), "Gear": ("gear", 1.0),
    "SteeringWheelAngle": ("steer", RAD2DEG), "LatAccel": ("lat_g", 1 / G),
    "LongAccel": ("long_g", 1 / G), "YawRate": ("yaw_rate", RAD2DEG),
    "RPM": ("rpm", 1.0), "Lat": ("lat", 1.0), "Lon": ("lon", 1.0),
    "PlayerTrackSurface": ("surface", 1.0), "PlayerTrackSurfaceMaterial": ("surface_material", 1.0),
    "PlayerCarMyIncidentCount": ("incidents", 1.0),
    "BrakeABSactive": ("abs", 1.0),   # 1 while ABS cuts brake pressure
}
CONTEXT = ["FuelLevel", "TrackTempCrew", "AirTemp", "LFwearM", "RFwearM", "LRwearM", "RRwearM",
           "LFtempCM", "RFtempCM", "LRtempCM", "RRtempCM"]
COLS = ["t", "dist", "speed", "brake", "throttle", "gear", "steer", "lat_g", "long_g", "yaw_rate", "rpm", "lat", "lon",
        "surface", "surface_material", "incidents", "abs"]

# Data targets live in checklist.json, so they can change without touching code.
DEFAULT_CHECKLIST = {
    "targets": {"clean_within": 0.015, "clean_laps": 8, "slow_laps_per_section": 10,
                "min_gate_s": 0.02, "track_temp_drift_c": 3.0, "experiment_every": 2, "experiment_after_clean": 4,
                "offtrack_policy": "incidents", "offtrack_short_s": 0.3,
                "warmup_laps": 3, "smoke_test_laps": 3},
    "items": [{"id": "warmup", "type": "auto", "label": "Warm-up laps"},
              {"id": "smoke_test", "type": "auto", "label": "Smoke test"},
              {"id": "clean_laps", "type": "auto", "label": "Clean laps"},
              {"id": "slow_laps_per_section", "type": "auto", "label": "Laps losing time, per section"},
              {"id": "track_temp", "type": "auto", "label": "Track temp steady"},
              {"id": "offtracks", "type": "auto", "label": "Off-tracks (with incident points: only the corners they spoiled are left out)"},
              {"id": "drive_minutes", "type": "auto", "label": "Driving time"}],
    "experiments": [["brake_point", "BRAKE 20 m EARLY"]],
}


def app_dir() -> Path:
    """Folder of the script, or of the .exe when built with pyinstaller."""
    return Path(sys.executable).parent if getattr(sys, "frozen", False) else Path(__file__).parent


def load_checklist(path: Path | None) -> dict:
    p = path or app_dir() / "checklist.json"
    if not p.exists():
        print(f"No {p.name} found; using built-in targets.")
        return DEFAULT_CHECKLIST
    cl = json.loads(p.read_text())
    cl["targets"] = {**DEFAULT_CHECKLIST["targets"], **cl.get("targets", {})}
    return cl


# ---------------------------------------------------------------- recording

def busy(row: dict) -> bool:
    return row["brake"] > 0.05 or row["throttle"] < 0.95 or abs(row["steer"]) > 15


def read_row(ir) -> dict:
    row = {}
    for var, (col, scale) in CHANNELS.items():
        v = ir[var]
        row[col] = np.nan if v is None else float(v) * scale
    return row


def read_context(ir) -> dict:
    return {v: round(float(ir[v]), 3) for v in CONTEXT if ir[v] is not None}


def ir_sector_starts(ir) -> list[float]:
    """Sector start points (fraction of the lap) from iRacing's session info."""
    try:
        secs = ir["SplitTimeInfo"]["Sectors"]
        return sorted(float(x["SectorStartPct"]) for x in secs)
    except Exception:
        return []


def slug(text: str) -> str:
    """'Corvette Z06 GT3.R' -> 'corvette-z06-gt3-r': safe and readable in a file name."""
    return re.sub(r"[^a-z0-9]+", "-", str(text).lower()).strip("-") or "unknown"


def track_length_m(ir) -> float | None:
    try:
        return float(ir["WeekendInfo"]["TrackLength"].split()[0]) * 1000
    except Exception:
        return None


def trim_start(rows: list[dict], length: float | None) -> list[dict]:
    """Drop leftover samples from the previous lap (Lap can tick over before LapDist resets)."""
    half = 0.5 * (length or max(r["dist"] for r in rows))
    i = 0
    while i < len(rows) and rows[i]["dist"] > half:
        i += 1
    return rows[i:]


def complete(rows: list[dict], length: float | None) -> bool:
    if len(rows) < 100 or not rows[0]["dist"] <= 50:
        return False
    return length is None or rows[-1]["dist"] > 0.97 * length


class Session:
    """Saves laps and keeps what the between-lap report needs."""

    def __init__(self, out: Path, track: dict | None, checklist: dict | None = None, auto_name: bool = False):
        """auto_name: `out` is the parent folder (laps); the session folder inside it is named
        track_car_date_time once iRacing says which track and car (see name_from_iracing)."""
        self.stamp = time.strftime("%Y-%m-%d_%H%M")
        self.auto_name = auto_name
        if auto_name:
            out = out / f"session_{self.stamp}"   # fallback name until iRacing connects
        self.out, self.track = out, track
        self.cl = checklist or DEFAULT_CHECKLIST
        self.T = self.cl["targets"]
        self.state: dict = {"phase": "WARM UP", "lap": "Waiting for the first full lap...", "items": [], "next": "", "experiment": ""}
        if not auto_name:
            out.mkdir(parents=True, exist_ok=True)
        self.ctx = self._load_json("lap_context.json")
        self.experiments = self._load_json("experiments.json")
        self.insights = self._load_json("insights.json")   # corner notes shown live, rated in the Finish panel
        self.replay = self._load_json("replay_index.json")
        self.tries = self._load_json("tries.json")         # stretches between active resets
        self.try_names: dict[float, str] = {}              # start time -> try already on disk
        self.logging = False                # True once samples are coming in from iRacing
        self.started: float | None = None   # time the first lap was saved
        self.ir = None                      # live iRacing connection, for disk telemetry on/off
        self.ir_sectors: list[float] = self._load_json("sectors.json").get("start_pct", [])
        self.saved: list[str] = []          # laps saved in this run (for the smoke test)
        self.laps: dict[str, pd.DataFrame] = {}
        self.n = len(list(out.glob(f"{out.name}_lap*.csv")))
        self.pending_experiment: dict | None = None   # staged mistake for the lap being driven
        self.next_experiment: dict | None = None      # announced for the lap after
        self.normal_at_last_exp = -self.T["experiment_every"]   # first suggestion right after the baseline
        self.focus: dict | None = None     # last lap's one insight, counted down to on this lap
        self.slow_hits: dict[str, set] = {}   # corner -> laps that were clearly slow there (never shrinks)
        self.norm_from = 0                  # 'your usual' uses laps saved from here on (Reset usual button)
        self.skip_warmup = False            # Skip warm-up button: laps count from the one being driven
        self._bad: tuple = (None, {})       # where offs and incidents spoiled each lap (see bad_at)
        self._feat_cache: dict = {}
        self.gaps: dict[str, list] = {}    # per lap: (from_m, to_m) where samples went missing > 0.5 s
        self.focus_mode = FocusMode(self)   # one-corner practice with active reset, off until you pick a corner

    def _load_json(self, name):
        p = self.out / name
        return json.loads(p.read_text()) if p.exists() else {}

    def _save_json(self, name, data):
        self.out.mkdir(parents=True, exist_ok=True)
        (self.out / name).write_text(json.dumps(data, indent=2))

    def name_from_iracing(self, ir) -> None:
        """Descriptive session folder: e.g. laps/fuji-gp_corvette-z06-gt3-r_2026-12-14_1703.
        Only before the first lap is saved, so a session never splits across folders."""
        if not self.auto_name or self.saved:
            return
        try:
            track = ir["WeekendInfo"]["TrackName"]
            me = ir["DriverInfo"]["DriverCarIdx"]
            car = next(d for d in ir["DriverInfo"]["Drivers"] if d["CarIdx"] == me)["CarScreenNameShort"]
        except Exception:
            return                         # keep the fallback name
        name = f"{slug(track)}_{slug(car)}_{self.stamp}"
        self.out = self.out.parent / name
        self.n = len(list(self.out.glob(f"{name}_lap*.csv")))
        print(f"Session folder: {self.out}")

    def save_lap(self, rows, ctx_start, ctx_end, session_num: int = 0, after_reset: bool = False) -> str:
        self.out.mkdir(parents=True, exist_ok=True)
        self.n += 1
        name = f"{self.out.name}_lap{self.n:02d}"
        df = pd.DataFrame(rows)
        df["t"] = df["t_abs"] - df["t_abs"].iloc[0]
        df[COLS].to_csv(self.out / f"{name}.csv", index=False)
        ctx = {f"{k}_start": v for k, v in ctx_start.items()}
        ctx.update({f"{k}_end": v for k, v in ctx_end.items() if k != "official_lap_time"})
        # After a reset iRacing's last lap time is not this lap's: use the measured time.
        official = None if after_reset else ctx_end.get("official_lap_time")
        if after_reset:
            ctx["after_reset"] = True      # started from a saved reset point before the line (tyres, fuel restored)
        offs = offtrack_events(df)
        if offs:
            ctx["offtracks"] = offs        # where and on what surface the car left the track
        inc = df["incidents"].dropna()
        if len(inc):
            ctx["incidents_added"] = int(inc.iloc[-1] - inc.iloc[0])
        jumps = reset_jumps(df, "t_abs")
        if jumps:
            ctx["reset"] = f"active reset at {jumps[0]:.0f} m"   # timing is meaningless: never counted
        if self.n <= self.T["warmup_laps"] and not self.skip_warmup:
            ctx["warmup"] = True           # first laps of a session: tyres and driver warming up
        if "FuelLevel" in ctx_start and "FuelLevel" in ctx_end:
            ctx["fuel_used"] = round(ctx_start["FuelLevel"] - ctx_end["FuelLevel"], 3)
        self.ctx[name] = ctx
        self._save_json("lap_context.json", self.ctx)
        # Where this lap sits in the iRacing replay: jump_to_replay.py adds the in-lap time.
        self.replay[name] = {"session_num": int(session_num), "lap_start_s": round(float(df["t_abs"].iloc[0]), 3)}
        self._save_json("replay_index.json", self.replay)
        if self.pending_experiment:
            # done: inferred from the telemetry once the lap is resampled (no click needed).
            self.experiments[name] = {**self.pending_experiment, "done": None}
            self._save_json("experiments.json", self.experiments)
            self.pending_experiment = None
        self.laps[name] = resample_by_distance(df[COLS])
        self.gaps[name] = sample_gaps(df[COLS])
        e = self.experiments.get(name)
        if e and "start_m" in e:          # did you actually do it? Only True counts as a known answer.
            e["done"] = staged_done(self.laps[name], list(self._counted().values()), e["start_m"], e["end_m"], e["cause"],
                                    raw=df[COLS])
            self._save_json("experiments.json", self.experiments)
        if not ctx.get("reset"):          # backstop: a lap far faster than usual is a missed reset
            times = {k: float(v["t"].iloc[-1] - v["t"].iloc[0]) for k, v in self.laps.items()
                     if not self.ctx.get(k, {}).get("reset") and not self.ctx.get(k, {}).get("warmup")}
            if name in too_fast(times):
                ctx["reset"] = "suspect: much faster than usual"
                self._save_json("lap_context.json", self.ctx)
        # iRacing's LapLastLapTime can lag a lap behind when we read it at the line.
        # Give it to whichever recent lap (this one or the one before) it matches.
        if official:
            # The closest one, not the first: laps are often within 0.5 s of each other.
            off = {k: abs(official - float(self.laps[k]["t"].iloc[-1] - self.laps[k]["t"].iloc[0]))
                   for k in [name] + self.saved[-1:]}
            k = min(off, key=off.get)
            if off[k] < 0.5:
                self.ctx[k]["official_lap_time"] = official
                self._save_json("lap_context.json", self.ctx)
        if self.started is None:          # count driving time from the start of the first lap
            self.started = time.time() - float(df["t"].iloc[-1])
        self.saved.append(name)
        return name

    # ------------------------------------------------------------ tries (between active resets)

    def save_try(self, rows: list[dict], info: dict, result: dict | None = None) -> str | None:
        """Keep one stretch between resets as <session>_tryNN.csv, if it holds a whole corner.
        A drill try is saved when it crosses its finish and again, longer, at the next reset."""
        rows = after_line(rows)
        if len(rows) < 60:
            return None
        key = round(float(rows[0]["t_abs"]), 3)
        name = self.try_names.get(key)
        a, b = rows[0]["dist"], rows[-1]["dist"]
        if name is None and not result:
            cs = self.corners()
            whole = any(a <= max(c["start_m"], 5) and b >= c["end_m"] - 5 for c in cs) if cs else b - a > 300
            if not whole:
                return None
        self.out.mkdir(parents=True, exist_ok=True)
        if name is None:
            used = [int(p.stem.rsplit("_try", 1)[-1]) for p in self.out.glob("*_try*.csv")
                    if p.stem.rsplit("_try", 1)[-1].isdigit()]
            name = f"{self.out.name}_try{max(used, default=0) + 1:02d}"
            self.try_names[key] = name
        df = pd.DataFrame(rows)
        df["t"] = df["t_abs"] - df["t_abs"].iloc[0]
        df[COLS].to_csv(self.out / f"{name}.csv", index=False)
        e = {"focus_corner": None, **self.tries.get(name, {}), **info, **(result or {}),
             "from_m": round(a, 1), "to_m": round(b, 1), "lap_start_s": key}
        inc = df["incidents"].dropna()
        e["incidents_added"] = int(inc.iloc[-1] - inc.iloc[0]) if len(inc) else 0
        e["offtracks"] = offtrack_events(df)
        self.tries[name] = e
        self._save_json("tries.json", self.tries)
        return name

    def drop_try(self, rows: list[dict]) -> None:
        """The try went on to become a full lap, which is saved as a lap: don't keep it twice."""
        name = self.try_names.pop(round(after_line(rows)[0]["t_abs"], 3), None)
        if name:
            (self.out / f"{name}.csv").unlink(missing_ok=True)
            self.tries.pop(name, None)
            self._save_json("tries.json", self.tries)

    # ------------------------------------------------------------ report

    def sections(self, length: float) -> list[tuple[str, float, float, list]]:
        if self.track:
            return [(cx["name"], cx["start_m"], cx["end_m"], cx["corners"]) for cx in self.track["complexes"]]
        if self.ir_sectors:                # iRacing's own sector split for this track
            pcts = self.ir_sectors + [1.0]
            return [(f"S{i + 1}", pcts[i] * length, pcts[i + 1] * length, []) for i in range(len(pcts) - 1)]
        step = length / 10
        return [(f"S{i + 1}", i * step, (i + 1) * step, []) for i in range(10)]

    def _items(self, auto: dict) -> list[dict]:
        items = []
        for it in self.cl["items"]:
            if it.get("type") == "auto" and it["id"] in auto:
                value, done, *extra = auto[it["id"]]     # extra: counts drawn as pills in the window
                items.append({"id": it["id"], "label": it["label"], "value": value, "done": done, "manual": False,
                              **(extra[0] if extra else {})})
            elif it.get("type") == "manual":
                items.append({"id": it["id"], "label": it["label"], "value": "", "done": None, "manual": True})
        return items

    def smoke_test(self) -> tuple[str, bool, str]:
        """After the first few laps: are the files there, readable, complete, with GPS?"""
        need = self.T["smoke_test_laps"]
        if len(self.saved) < need:
            return f"{len(self.saved)}/{need} laps saved", False, ""
        problems = []
        for name in self.saved[:need]:
            try:
                d = pd.read_csv(self.out / f"{name}.csv")
            except Exception:
                problems.append(f"{name}.csv won't open")
                continue
            if len(d) < 200:
                problems.append(f"{name} has only {len(d)} samples")
            if d[["lat", "lon"]].notna().mean().min() < 0.5:
                problems.append("no GPS in the live feed")
        if not problems:
            return "passed", True, ""
        if set(problems) == {"no GPS in the live feed"}:   # not fatal: the .ibt file has it
            return "passed, but no GPS live (the .ibt file covers it)", True, ""
        problems = [p for p in problems if p != "no GPS in the live feed"]
        hint = "Smoke test failed: " + "; ".join(sorted(set(problems))) + ". Keep driving; use the .ibt file afterwards."
        return "; ".join(sorted(set(problems))), False, hint

    # ------------------------------------------------------------ end of session

    def summary(self, top: int = 3) -> list[dict]:
        """Biggest time left on the table per corner (T1, T2...; sectors if none found): median clean lap vs your best there,
        with the inputs that differ most. Facts from the data, not coaching."""
        warm = {k for k in self.laps if self.ctx.get(k, {}).get("warmup") or self.ctx.get(k, {}).get("reset")}
        normal = {k: v for k, v in self.laps.items() if k not in self.experiments and k not in warm}
        if len(normal) < 3:
            return []
        length = float(next(iter(normal.values()))["dist"].iloc[-1])
        out = []
        zones = [(c["name"], c["start_m"], c["end_m"]) for c in self.corners(normal)] or \
                [(sec, a, b) for sec, a, b, _ in self.sections(length)]
        for sec, a, b in zones:
            ts = {k: segment_time(v, a, b) for k, v in normal.items() if not self.spoiled_at(k, a, b)}
            if len(ts) < 3:
                continue
            best_k = min(ts, key=ts.get)
            med = float(np.median(list(ts.values())))
            med_k = min(ts, key=lambda k: abs(ts[k] - med))
            loss = round(med - ts[best_k], 3)
            size = "easy_win" if loss > 0.3 else "medium" if loss >= 0.1 else "fine_tune"
            out.append({"section": sec, "loss_s": loss, "size": size,
                        "why": self._why({k: normal[k] for k in ts}, a, b, med_k, best_k)})
        order = {"easy_win": 0, "medium": 1, "fine_tune": 2}   # easy wins first, then by size of loss
        return sorted(out, key=lambda r: (order[r["size"]], -r["loss_s"]))[:top]

    @staticmethod
    def _why(laps: dict, a: float, b: float, typical: str, best: str) -> str:
        feats = {k: corner_features(segment(v, a, b)) for k, v in laps.items()}
        # feature: (text, word if typical > best, word if lower, smallest difference worth saying)
        words = {"brake_on_m": ("brake {:.0f} m {}", "later", "earlier", 3),
                 "min_kmh": ("min speed {:.1f} km/h {}", "higher", "lower", 1),
                 "throttle_on_m": ("throttle {:.0f} m {}", "later", "earlier", 5),
                 "coast_m": ("{:.0f} m {} coasting", "more", "less", 3),
                 "min_throttle": ("throttle dips {:.0%} {}", "less", "more", 0.05)}
        scored = []
        for f, (fmt, up, down, floor) in words.items():
            vals = np.array([feats[k].get(f, np.nan) for k in laps], dtype=float)
            vals = vals[~np.isnan(vals)]
            d = feats[typical].get(f, np.nan) - feats[best].get(f, np.nan)
            if len(vals) < 3 or d != d or abs(d) < floor:
                continue
            spread = 1.4826 * float(np.median(np.abs(vals - np.median(vals)))) or 1e-6
            scored.append((abs(d) / spread, fmt.format(abs(d), up if d > 0 else down)))
        scored = [x for x in sorted(scored, reverse=True) if x[0] >= 2][:2]
        return ("Typical lap vs your best: " + ", ".join(t for _, t in scored)) if scored else "No single input stands out."

    # ------------------------------------------------------------ live corner recap

    def reset_norm(self) -> None:
        """Reset usual: 'your usual' restarts from the next lap (e.g. once you've got faster
        on a new track and the old laps no longer describe how you drive now)."""
        self.norm_from = len(self.saved)
        need = int(variance_settings()["min_laps"])
        self.state = {**self.state, "phase": "WARM UP", "recap": {"waiting": f"Usual reset. Recap starts after {need} clean laps (0/{need}).",
                                                 "title": "Usual reset", "have": 0, "need": need}}
        print(f"\nUsual reset after {self.saved[-1] if self.saved else 'no laps'}.")

    def _feats(self, k: str, a: float, b: float) -> dict:
        key = (k, a, b)
        if key not in self._feat_cache:
            try:
                seg = segment(self.laps[k], a, b)
                f = corner_features(seg)
                try:                                   # turn-in, lift, unwind, pickup to full
                    from label_app import extra_features
                    f.update(extra_features(seg, {}))
                except Exception:
                    pass
                self._feat_cache[key] = f
            except Exception:
                self._feat_cache[key] = {}
        return self._feat_cache[key]

    def recap(self, name: str, clean: list[str]) -> dict:
        """This lap, corner by corner, against your usual: the median of your clean laps (since
        the last Reset usual), in units of your normal lap-to-lap spread (N x), the same measure
        as the labeling screen's 'vs your usual' (variance_settings.json). Corners outside your
        usual get the inputs that differ most from usual in plain words. Pure math, no AI."""
        S = variance_settings()
        need, edge = int(S["min_laps"]), float(S["outside_usual_x"])
        if self.ctx.get(name, {}).get("reset"):
            return {"waiting": "Reset lap: no recap."}
        base = [k for k in clean if k != name and k in self.saved[self.norm_from:]]   # usual = your OTHER clean laps
        if len(base) < need:
            since = " since reset" if self.norm_from else ""
            return {"waiting": f"Starts after {need} clean laps{since} ({len(base)}/{need}).",
                    "title": "Corner recap", "have": len(base), "need": need}
        everyone, run = base, self.laps[name]
        exp = self.experiments.get(name) or {}
        rows = []
        for i, c in enumerate(self.corners(self._counted())):
            a, b = c["start_m"], c["end_m"]
            base = [k for k in everyone if not self.spoiled_at(k, a, b)]
            # carried here from an off in an earlier corner: says nothing about how you drove this one
            carried = self.spoiled_at(name, a, b) and not any(a <= x <= b for x, _ in self.bad_at()[name])
            if len(base) < need or carried:
                continue
            ts = [segment_time(self.laps[k], a, b) for k in base]
            sp = max(normal_spread(ts, S) or 0.0, float(S.get("live_min_time_spread_s", 0.01)))
            d = segment_time(run, a, b) - float(np.median(ts))
            x = abs(d) / sp
            row = {"corner": c["name"], "d": round(d, 2), "x": round(x, 1), "out": x > edge, "why": "", "i": i}
            gap = any(g0 <= b and g1 >= a for g0, g1 in self.gaps.get(name, []))
            if row["out"]:
                row["why"], row["inputs"] = ("data gap here", []) if gap else self._why_vs_usual(name, base, a, b, S, edge)
            if exp.get("corner") == c["name"]:
                row["why"] = {True: "experiment: done", False: "experiment: not seen"}.get(exp.get("done"), "experiment")
                row["inputs"] = []
            rows.append(row)
        # outside your usual first (biggest first), then the rest in track order
        rows.sort(key=lambda r: (not r["out"], -r["x"] if r["out"] else r["i"]))
        # The one thing to work on next lap: the corner that lost the most time beyond normal
        # AND has a pedal input that clearly differed (brake, throttle, lift, coasting), so you
        # know what to change. Corners where only speeds differed aren't shown live.
        focus = next((r for r in rows if r["out"] and r["d"] > 0 and r.get("inputs")), None)
        if focus:
            c = next(c for c in self.corners(self._counted()) if c["name"] == focus["corner"])
            focus = {**focus, "start_m": c["start_m"], "end_m": c["end_m"]}
        return {"rows": rows, "n_base": len(everyone), "focus": focus}

    def _why_vs_usual(self, name: str, base: list[str], a: float, b: float, S: dict, edge: float) -> tuple[str, list]:
        """The inputs that differ most from usual, in words, and their keys (for ratings)."""
        try:
            from label_app import FEATURES, phrase     # the labeling screen's wording
        except Exception:
            return "", []
        run = self._feats(name, a, b)
        scored = []
        brakes = lambda k: self._feats(k, a, b).get("brake_on_m", np.nan) == self._feats(k, a, b).get("brake_on_m", np.nan)
        lift = lift_input(brakes(name), sum(brakes(k) for k in base) > len(base) / 2)
        for f, floor in (S.get("live_inputs") or {}).items():
            if f in ("throttle_off_m", "lift_to_brake_m") and f != lift:
                continue
            vals = [self._feats(k, a, b).get(f) for k in base]
            vals = [v for v in vals if v is not None and v == v]
            v = run.get(f)
            sp = normal_spread(vals, S)
            if v is None or v != v or sp is None:
                continue
            d = float(v) - float(np.median(vals))
            if abs(d) < float(floor) or abs(d) > float((S.get("live_max_diff") or {}).get(f, np.inf)):
                continue
            x = abs(d) / max(sp, 1e-9)
            if x > edge and f in FEATURES:
                scored.append((x, phrase(f, d, FEATURES[f][1]), f))
        scored = sorted(scored, reverse=True)[:int(S.get("live_max_reasons", 2))]
        return ", ".join(t for _, t, _ in scored), [f for _, _, f in scored]

    def log_insights(self, name: str, recap: dict) -> None:
        """Keep each corner note the window showed, so you can rate it useful or useless at
        the Finish panel (insights.json). Ratings tell us which inputs and thresholds to keep."""
        self.focus = recap.get("focus")     # counted down to on the next lap (see cue)
        shown = [recap["focus"]] if recap.get("focus") else []
        for r in shown:
            self.insights[f"{name}|{r['corner']}"] = {
                "lap": name, "corner": r["corner"], "d_s": r["d"], "x": r["x"], "why": r["why"],
                "inputs": r["inputs"], "rating": None}
        if shown:
            self._save_json("insights.json", self.insights)

    def rate_insights(self, ratings: dict) -> None:
        for k, v in ratings.items():
            if k in self.insights:
                self.insights[k]["rating"] = v
        self._save_json("insights.json", self.insights)

    def corners(self, laps: dict | None = None) -> list[dict]:
        """Corners T1, T2... in track order: from the track file, else found automatically on
        the fastest lap (same as the label sheets). Recomputed only when the laps change."""
        if self.track:
            return [c for cx in self.track["complexes"] for c in cx["corners"]]
        laps = laps if laps is not None else self._counted()
        key = len(laps)
        if not laps or getattr(self, "_corner_key", None) == key:
            return getattr(self, "_corner_cache", [])
        try:
            from make_label_sheets import auto_track
            track = auto_track(laps, self.out)
            found, self.turns_confirmed = [c for cx in track["complexes"] for c in cx["corners"]], track["turns_confirmed"]
        except Exception:
            found = []
        self._corner_key, self._corner_cache = key, found
        return found

    @property
    def warming_up(self) -> bool:
        """The lap being driven won't count: still one of the first few, and warm-up wasn't skipped."""
        return not self.skip_warmup and self.n < self.T["warmup_laps"]

    def skip_warm_up(self) -> None:
        """Skip warm-up: every lap counts from the one being driven. Laps already saved as warm-up stay out."""
        self.skip_warmup = True
        self.state = {**self.state, "phase": "GREEN GREEN GREEN", "next": "Warm-up skipped. This lap counts.",
                      "items": [i for i in self.state.get("items", []) if i["id"] != "warmup"]}
        print("\nWarm-up skipped: laps count from this one.")

    def bad_at(self) -> dict:
        """Per counted lap, where an off or incident spoiled it. Its other corners count."""
        laps = self._counted()
        if self._bad[0] != set(laps):
            policy = (self.T.get("offtrack_policy", "incidents"), float(self.T.get("offtrack_short_s", 0.3)))
            self._bad = (set(laps), off_stretches(laps, self.ctx, policy))
        return self._bad[1]

    def spoiled_at(self, lap: str, a: float, b: float) -> bool:
        return spoiled(self.bad_at().get(lap), a, b)

    def _counted(self) -> dict:
        skip = {k for k in self.laps if self.ctx.get(k, {}).get("warmup") or self.ctx.get(k, {}).get("reset")}
        return {k: v for k, v in self.laps.items() if k not in self.experiments and k not in skip}

    def corner_at(self, m: float) -> str:
        """Name of the corner at this distance, or the nearest one ('near T3')."""
        cs = self.corners()
        if not cs:
            return ""
        for c in cs:
            if c["start_m"] <= m <= c["end_m"]:
                return c["name"]
        near = min(cs, key=lambda c: min(abs(m - c["start_m"]), abs(m - c["end_m"])))
        return f"near {near['name']}"

    def section_label(self, sec: str, a: float, b: float) -> str:
        """'S2 (T3-T5)': sectors are hard to place, corner numbers are not."""
        inside = [c["name"] for c in self.corners() if a <= (c["start_m"] + c["end_m"]) / 2 <= b]
        if not inside:
            return sec
        return f"{sec} ({inside[0]})" if len(inside) == 1 else f"{sec} ({inside[0]}-{inside[-1]})"

    def cue(self, dist: float, speed_kmh: float) -> None:
        """While a staged lap is driven: count down to its corner, then say NOW. Otherwise
        count down to the corner of last lap's insight (focus_m: meters to go, shown as a bar)."""
        e = self.pending_experiment
        if not e or "start_m" not in e:
            f = getattr(self, "focus", None)
            if f:
                window = max(150.0, speed_kmh / 3.6 * 6)               # about 6 s before the corner
                to_go = f["start_m"] - dist
                left = int(to_go // 25 + 1) * 25 if 0 < to_go <= window else (0 if f["start_m"] <= dist <= f["end_m"] else None)
                if left != self.state.get("focus_m"):
                    self.state = {**self.state, "focus_m": left, "focus_window": int(window)}
            return
        to_go = e["start_m"] - dist
        if 0 < to_go <= max(150.0, speed_kmh / 3.6 * 6):     # about 6 s before the corner
            cue = f"{e['corner']} IN {int(to_go // 50 + 1) * 50} m"
        elif e["start_m"] <= dist <= e["end_m"]:
            cue = "NOW"
        else:
            cue = ""
        if cue != self.state.get("cue"):
            self.state = {**self.state, "cue": cue}

    def save_notes(self, notes: dict) -> None:
        old = self._load_json("session_notes.json")
        old[time.strftime("%Y-%m-%d %H:%M")] = notes
        self._save_json("session_notes.json", old)

    def report(self, name: str, experiments_on: bool) -> list[str]:
        """Update self.state (shown in the window) and return it as terminal lines."""
        T = self.T
        if self.focus_mode.on:             # one thing at a time: no staged mistakes while drilling
            experiments_on, self.pending_experiment, self.next_experiment = False, None, None
        warm = {k for k in self.laps if self.ctx.get(k, {}).get("warmup")}
        resets = {k for k in self.laps if self.ctx.get(k, {}).get("reset")}
        normal = {k: v for k, v in self.laps.items() if k not in self.experiments and k not in warm | resets}

        def lap_t(k):
            return self.ctx.get(k, {}).get("official_lap_time") or float(self.laps[k]["t"].iloc[-1] - self.laps[k]["t"].iloc[0])

        times = {k: lap_t(k) for k in normal}
        smoke_value, smoke_ok, smoke_problem = self.smoke_test()
        minutes = (time.time() - self.started) / 60 if self.started else 0.0
        common_items = {
            "warmup": ("skipped", True) if self.skip_warmup else (f"{min(len(warm), T['warmup_laps'])}/{T['warmup_laps']} (not counted)", len(warm) >= T["warmup_laps"],
                       {"count": [min(len(warm), T["warmup_laps"]), T["warmup_laps"]]}),
            "smoke_test": (smoke_value, smoke_ok),
            "drive_minutes": (f"{minutes:.0f} min", True),   # shown for reference, no target
        }
        if not times:
            tag = ("reset lap, not counted" if self.ctx.get(name, {}).get("reset")
                   else "warm-up lap" if name in warm else "experiment lap")
            warm_done = self.skip_warmup or len(warm) >= T["warmup_laps"]
            phase = "WARM UP"     # no counted laps yet: nothing to compare against
            # The moment warm-up ends, say so: the next lap already counts.
            nxt = smoke_problem or ("Warm-up done. From now on every lap counts: drive normally."
                                    if warm_done else "Warm up. These laps don't count.")
            self.state = {"phase": phase, "lap": f"{name} saved ({tag}).", "items": self._items(common_items),
                          "next": nxt, "experiment": "", "recap": self.recap(name, [])}
            return [f"== {phase} ==", self.state["lap"], f"NEXT: {nxt}"]
        bad = self.bad_at()
        best_id = min([k for k in times if k not in bad] or times, key=times.get)
        best = times[best_id]
        clean = clean_times(times, self.laps, bad, T["clean_within"])      # a lap with an off: judged on the rest of it
        cs = self.corners(self._counted())
        n_clean = min((sum(not self.spoiled_at(k, c["start_m"], c["end_m"]) for k in clean) for c in cs),     # at the corner
                      default=sum(k not in bad for k in clean))                                               # with the fewest
        this_t = lap_t(name)
        tag = (" (reset, not counted)" if name in resets else " (experiment)" if name in self.experiments else "")
        lap_line = f"{name}{tag}: {this_t:.3f} s | best {best:.3f}"

        # Measured checklist values.
        length = float(self.laps[best_id]["dist"].iloc[-1])
        # Slow laps per corner: laps where a corner was slower than your usual by more than
        # normal (the same test as the corner recap), experiment laps included. Counted once
        # and kept, so the count never drops when your best or your usual moves (it used to
        # be recounted every lap against iRacing sectors, which looked like a reset).
        recap = self.recap(name, clean)
        for r in recap.get("rows", []):
            if r["out"] and r["d"] > 0:
                self.slow_hits.setdefault(r["corner"], set()).add(name)
        sections, weak = [], []
        if "rows" in recap or self.slow_hits:
            for c in self.corners(self._counted()):
                n = len(self.slow_hits.get(c["name"], ()))
                sections.append((c["name"], n))
                if n < T["slow_laps_per_section"]:
                    weak.append((n, c["name"]))
        temps = [c.get("TrackTempCrew_start") for c in (self.ctx.get(k, {}) for k in normal)
                 if c.get("TrackTempCrew_start") is not None]
        drift = (max(temps) - min(temps)) if temps else 0.0

        where = []
        for k in self.laps:
            for e in self.ctx.get(k, {}).get("offtracks", []):
                sec = self.corner_at(e["start_m"]) or next(
                    (sn for sn, a, b, _ in self.sections(length) if a <= e["start_m"] <= b), "?")
                dur = e.get("duration_s")      # None for an off-track known only from an incident point
                where.append(f"{sec} ({e['surface']}" + (f", {dur:.1f} s)" if dur is not None else ")"))
        auto = {
            **common_items,
            "offtracks": (f"{len(where)}" + (": " + ", ".join(where[-3:]) if where else ""), True),
            "clean_laps": (f"{n_clean}/{T['clean_laps']}, under {laptime_text(best * (1 + T['clean_within']))}",
                           n_clean >= T["clean_laps"],
                           {"count": [n_clean, T["clean_laps"]], "note": f"under {laptime_text(best * (1 + T['clean_within']))}"}),
            "slow_laps_per_section": (
                ", ".join(f"{s} {n}/{T['slow_laps_per_section']}" for s, n in sections) or "after 3 clean laps",
                bool(sections) and not weak,
                {"counts": [[sec, n, T["slow_laps_per_section"]] for sec, n in sections]}),
            "track_temp": (f"moved {drift:.1f} C (max {T['track_temp_drift_c']:.0f})", drift <= T["track_temp_drift_c"]),
        }
        items = self._items(auto)

        # One next action, most important first.
        if smoke_problem:
            nxt = smoke_problem
        elif n_clean < T["clean_laps"]:
            nxt = f"Drive {T['clean_laps'] - n_clean} more clean laps."
        elif drift > T["track_temp_drift_c"]:
            nxt = "Track temp has moved a lot. Consider a new session."
        elif weak:
            nxt = f"Keep driving normally. Thin data at {min(weak)[1]}."
        else:
            nxt = "Enough data here. Click Finish session."

        # Staged mistakes are announced one lap ahead (NEXT LAP), then driven (THIS LAP, with a
        # heads-up just before the corner), then checked: did the telemetry change? (no click).
        if self.next_experiment:
            self.pending_experiment, self.next_experiment = self.next_experiment, None
        elif (experiments_on and not self.pending_experiment and n_clean >= T.get("experiment_after_clean", 4)
                and len(normal) - self.normal_at_last_exp >= T["experiment_every"] - 1):
            self.normal_at_last_exp = len(normal)
            # Every cause in turn (so all of them get staged), each at a corner it fits:
            # braking scenarios only where you brake, lift only where you don't.
            corners = self.corners(normal)
            scen = self.cl["experiments"]
            start = len(self.experiments) + getattr(self, "_exp_skip", 0)
            for i in range(len(scen)):
                entry = scen[(start + i) % len(scen)]
                cause, text, needs = entry[0], entry[1], (entry[2] if len(entry) > 2 else "")
                fits = [c for c in corners if needs == "" or c.get("brakes", True) == (needs == "brake")]
                if fits or not corners:
                    self._exp_skip = getattr(self, "_exp_skip", 0) + i
                    break
            pick = random.choice(fits) if corners and fits else {"name": random.choice([s[0] for s in self.sections(length)])}
            corner = pick["name"]
            text = text.format(c=corner) if "{c}" in text else f"{corner}  {text}"
            where = f"{pick['start_m'] / 1000:.1f} km into the lap" if "start_m" in pick else ""
            self.next_experiment = {"cause": cause, "corner": corner, "instruction": text, "where": where,
                                    **{k: pick[k] for k in ("start_m", "end_m") if k in pick}}
        now, soon = self.pending_experiment or {}, self.next_experiment or {}
        experiment = now.get("instruction", "")

        self.log_insights(name, recap)
        # What the window's big status word says: warming up until "usual" exists, a blue
        # EXPERIMENTING while a staged lap is driven, otherwise green.
        phase = ("EXPERIMENTING" if self.pending_experiment
                 else "WARM UP" if recap.get("need") and not self.skip_warmup else "GREEN GREEN GREEN")
        self.state = {"phase": phase, "lap": lap_line, "items": items, "next": nxt,
                      "experiment": experiment, "where": now.get("where", ""), "cue": "",
                      "experiment_next": soon.get("instruction", ""), "where_next": soon.get("where", ""),
                      "recap": recap}
        lines = [f"== {phase} ==", lap_line]
        lines += [f"[{'x' if i['done'] else ' '}] {i['label']}: {i['value']}" for i in items if not i["manual"]]
        lines.append(f"NEXT: {nxt}")
        lines += recap_lines(recap)
        if experiment:
            lines.append(f"THIS LAP >>> {experiment} <<<")
        if soon:
            lines.append(f"NEXT LAP >>> {soon['instruction']} <<< ({soon.get('where', '')})")
        return lines


# ---------------------------------------------------------------- main loop

def laptime_text(t: float) -> str:
    """Seconds as iRacing shows lap times: 49.701 or 1:28.123."""
    m, sec = divmod(t, 60)
    return f"{int(m)}:{sec:06.3f}" if m else f"{sec:.3f} s"


def sample_gaps(raw: pd.DataFrame, max_s: float = 0.5) -> list[tuple[float, float]]:
    """Where the recording missed samples for more than max_s: inputs there can't be trusted."""
    t, d = raw["t"].values, raw["dist"].values
    idx = np.nonzero(np.diff(t) > max_s)[0]
    return [(float(d[i]), float(d[i + 1])) for i in idx]


def recap_lines(recap: dict) -> list[str]:
    """The live corner recap as terminal lines."""
    if not recap:
        return []
    if "waiting" in recap:
        return [f"Last lap by corner: {recap['waiting']}"]
    out = ["Last lap by corner, vs your usual (+ = slower):"]
    for r in recap["rows"]:
        out.append(f"  {'!' if r['out'] else ' '} {r['corner']:<4} {r['d']:+.2f} s  {r['x']:.1f}x" + (f"  {r['why']}" if r["why"] else ""))
    return out


def _lap_worker(jobs: "queue.Queue", session: Session, experiments: bool) -> None:
    """Saves laps and updates the checklist off the sampling loop, so no samples are lost
    while a lap is written (seen at Lime Rock: a 4 s gap right after the line)."""
    while True:
        kind, rows, *rest = jobs.get()
        try:
            if kind == "lap":
                ctx_start, ctx_end, session_num, after_reset = rest
                session.drop_try(rows)
                name = session.save_lap(rows, ctx_start, ctx_end, session_num, after_reset)
                print("\n" + "\n".join(session.report(name, experiments)))
            elif kind == "try":            # a drill try or prove-it lap just crossed the corner's finish
                result = session.focus_mode.try_done(rows)
                if result:
                    session.save_try(rows, rest[0], result)
                    print(f"Try at {result['focus_corner']}: "
                          + (f"{result['diff_s']:+.2f} s {'HIT' if result['hit'] else 'miss, ' + result['why']}"
                             if "diff_s" in result else result["why"]))
            else:                          # "stretch": ended by a reset, or a lap that wasn't a full one
                session.save_try(rows, rest[0])
        except Exception as e:     # a report bug must never stop the recording
            traceback.print_exc()
            session.state = {**session.state, "lap": f"Checklist update failed: {e}",
                             "next": "Keep driving: laps are still being saved. Send this message to Claude."}
        finally:
            jobs.task_done()


class LapCutter:
    """Cuts the live samples into laps and, around active resets, tries. Knows nothing of the
    iRacing connection, so recorded laps can be played through it too."""

    def __init__(self, session: Session, jobs: "queue.Queue", dynamic: bool = False, straight_every: int = 6):
        self.s, self.jobs, self.dynamic, self.every = session, jobs, dynamic, straight_every
        self.length: float | None = None
        self.lap_no, self.prev = None, None
        self.run = 0                       # goes up at each reset
        self.after_reset = False           # no full lap since the last reset
        self.by_dist = False               # line seen by distance, lap number not changed yet
        self._new({}, "joined")

    def _new(self, ctx: dict, started_by: str) -> None:
        self.rows, self.ctx_start, self.started_by, self.on_pit, self.tick = [], ctx, started_by, False, 0

    def _info(self, session_num) -> dict:
        return {"run": self.run, "started_by": self.started_by, "session_num": int(session_num or 0)}

    def _keep_stretch(self, session_num) -> None:
        if self.rows and not self.on_pit:
            self.jobs.put(("stretch", self.rows, self._info(session_num)))

    def add(self, row: dict, lap: int, pit: bool, session_num, read_ctx, official) -> None:
        """One sample. read_ctx() and official() are only called when a lap ends."""
        fm = self.s.focus_mode
        L = self.length
        near_line = L is None or not 0.05 * L < row["dist"] < 0.95 * L
        # Over the line by distance too: the lap number isn't sure to count up after a reset.
        wrapped = bool(L and self.prev is not None and self.prev["dist"] > 0.95 * L and row["dist"] < 0.05 * L)
        late_count = lap != self.lap_no and self.by_dist and near_line   # line already handled a moment ago
        if self.prev is not None and is_jump(self.prev, row, self.length):
            self._keep_stretch(session_num)
            reset = not pit and row["speed"] > 20 and 0 <= row["t_abs"] - self.prev["t_abs"] < 5
            self.after_reset = reset
            if reset:
                self.run += 1
                fm.on_reset(row)
            else:
                fm.on_break()              # tow or back to the pits
            self._new(read_ctx(), "reset" if reset else "joined")
            self.lap_no = lap
        elif late_count:
            self.lap_no, self.by_dist = lap, False
        elif wrapped or (lap != self.lap_no and (self.lap_no is None or near_line)):   # crossed the line: close the lap
            rows = trim_start(self.rows, self.length) if self.rows else []
            if rows and not self.on_pit and self.lap_no is not None and complete(rows, self.length):
                ctx_end = read_ctx()
                off = official()
                if off and off > 0:
                    ctx_end["official_lap_time"] = round(float(off), 3)
                self.jobs.put(("lap", rows, self.ctx_start, ctx_end, session_num or 0, self.after_reset))
                self.after_reset = False
            elif self.lap_no is not None:
                self._keep_stretch(session_num)
            self._new(read_ctx(), "joined" if self.lap_no is None else "line")
            self.by_dist = lap == self.lap_no        # distance said so before the lap number did
            self.lap_no = lap
        elif lap != self.lap_no:           # iRacing renumbered the lap mid-track after a reset
            self.lap_no = lap
        if not near_line:
            self.by_dist = False
        self.prev = row
        if pit and not self.on_pit:
            self.on_pit = True
            fm.on_break()
        self.tick += 1
        if not self.dynamic or busy(row) or self.tick % self.every == 0:
            self.rows.append(row)
        if fm.on:
            if fm.live(row["dist"], row["speed"] or 0.0):
                self.jobs.put(("try", list(self.rows), self._info(session_num)))
        else:
            self.s.cue(row["dist"], row["speed"] or 0.0)   # heads-up before a staged corner


def run(ir, session: Session, dynamic: bool, experiments: bool, straight_every: int = 6) -> None:
    jobs: queue.Queue = queue.Queue()
    threading.Thread(target=_lap_worker, args=(jobs, session, experiments), daemon=True).start()
    cut = LapCutter(session, jobs, dynamic, straight_every)
    length = last_tick = None
    info_done = False
    print("Waiting for iRacing...")
    while True:
        if not (ir.is_initialized and ir.is_connected):
            session.logging = False
            ir.startup()
            if not (ir.is_initialized and ir.is_connected):
                time.sleep(1)
                continue
            info_done = False
        if not info_done:                  # track length and iRacing's sectors, once per connection
            session.name_from_iracing(ir)
            length = cut.length = track_length_m(ir)
            sectors = ir_sector_starts(ir)
            if sectors:
                session.ir_sectors = sectors
                session._save_json("sectors.json", {"start_pct": sectors, "track_length_m": length,
                                                    "track_id": (ir["WeekendInfo"] or {}).get("TrackName", ""),
                                                    "num_turns": int((ir["WeekendInfo"] or {}).get("TrackNumTurns") or 0)})
            print(f"Connected. Track length: {length} m. iRacing sectors: {len(sectors) or 'none (using 10 equal)'}")
            try:                           # same as pressing Alt+L: .ibt file with GPS, saved by iRacing
                ir.telem_command(1)
                print("iRacing disk telemetry turned on (no need for Alt+L).")
            except Exception as e:
                print(f"Could not turn on disk telemetry ({e}). Press Alt+L in the car.")
            session.ir = ir
            info_done = True
        ir.freeze_var_buffer_latest()      # waits for the next 60 Hz sample
        tick_id = ir["SessionTick"]
        if tick_id is not None and tick_id == last_tick:
            continue                       # same sample read twice
        last_tick = tick_id
        lap = ir["Lap"]
        if lap is None or ir["IsOnTrack"] is False:
            continue
        session.logging = True
        cut.add(read_row(ir), lap, bool(ir["OnPitRoad"]), ir["SessionNum"], lambda: read_context(ir),
                lambda: ir["LapLastLapTime"])


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--out", type=Path, help="folder for this session's laps (none: show the start screen)")
    ap.add_argument("--auto-name", action="store_true",
                    help="--out is the parent folder; the session folder is named track_car_date_time")
    ap.add_argument("--track", type=Path, help="track file with complexes (optional)")
    ap.add_argument("--checklist", type=Path, help="checklist file (default: checklist.json next to this program)")
    ap.add_argument("--dynamic", action="store_true", help="full detail in corners, 10 Hz on straights")
    ap.add_argument("--experiments", action="store_true", help="every few laps, suggest one deliberate change")
    ap.add_argument("--voice", action="store_true", help="speak the next step (Windows voice)")
    ap.add_argument("--no-window", action="store_true", help="terminal only, no checklist window")
    args = ap.parse_args()

    checklist = load_checklist(args.checklist)
    if args.out is None:          # double-clicked .exe: start panel with options and pre-start checks
        from logger_windows import start_screen
        choice = start_screen(checklist)
        if not choice:
            return
        args.out = Path(choice["out"])
        args.auto_name = choice.get("auto_name", False)
        args.track = Path(choice["track"]) if choice["track"] else None
        args.voice, args.experiments, args.dynamic = choice["voice"], choice["experiments"], choice["dynamic"]

    import irsdk  # pip install pyirsdk (Windows: reads iRacing's shared memory)

    session = Session(args.out, load_track(args.track) if args.track else None, checklist, auto_name=args.auto_name)
    session.state["items"] = [{"id": i["id"], "label": i["label"], "value": "", "done": False if i["type"] == "auto" else None,
                               "manual": i["type"] == "manual"} for i in session.cl["items"]]
    ir = irsdk.IRSDK()

    def logger():
        try:
            run(ir, session, args.dynamic, args.experiments)
        except KeyboardInterrupt:
            pass
        finally:
            ir.shutdown()

    if args.no_window:
        try:
            logger()
        finally:
            print("Stopped. Unfinished lap discarded.")
            after_session(app_dir().parent / "laps")
        return
    import threading
    from logger_windows import Overlay
    threading.Thread(target=logger, daemon=True).start()   # records in the background
    Overlay(session, "Data checklist", voice=args.voice).run()  # closing the window stops everything
    print("Stopped. Unfinished lap discarded.")
    after_session(app_dir().parent / "laps")


if __name__ == "__main__":
    main()
