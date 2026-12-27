"""Focus Mode: practise one corner with iRacing's active reset until good runs are repeatable.

You pick the corner (choices() gives the small stats beside each one), then:
  save    drive to the reset point the window counts down to, and save it there
  drill   reset, drive the corner, reset again. Each try gets its time against the target
          and, on a miss, the first input that differed. 4 hits in the last 5 clears it
  prove   3 full laps, from the same reset point or a new one (e.g. the start of the lap);
          the corner must hold in 2 of them. A pass straight after a reset only counts if the
          full lap is then driven, so going back over the corner alone never adds up

Target = the average of your best 3 runs of this corner in this session, not one lucky run.
Time decides a hit; inputs only explain a miss. iRacing doesn't share its own custom-sector
times with other apps, so resets are seen as jumps in track position and times are measured
here. Numbers to tune are in checklist.json under "focus".

No Tk and no iRacing in this file: record_laps.py feeds it, logger_windows.py draws `view`.
"""

from __future__ import annotations

import math
import threading

import numpy as np
import pandas as pd

from lap_tools import (corner_features, has_gap, incident_events, lift_input, normal_spread, resample_by_distance, segment,
                       segment_time, variance_settings)

DEFAULTS = {"min_laps": 4, "best_of": 3, "tolerance_s": 0.03, "last_tries": 5, "need_hits": 4,
            "prove_laps": 3, "prove_hits": 2, "finish_after_full_m": 300, "save_lead_s": 4.0, "reset_speed_kmh": 6.0}
# Which input to blame first: the earliest one in the corner that clearly differed (rubric v1.4 order).
FIRST_FAULT = ["brake_on_m", "peak_brake", "brake_release_m", "brake_off_m", "lift_to_brake_m", "throttle_off_m",
               "turn_in_m", "throttle_on_m", "steer_unwind_m", "pickup_to_full_m"]
MIN_LEAD_S = 1.5       # iRacing blends your inputs with the saved ones just after a reset


# ---------------------------------------------------------------- resets in the live feed

def is_jump(prev: dict, row: dict, length: float | None) -> bool:
    """True if the car was moved (active reset, tow, back to the pits) between two samples.
    Crossing the start/finish line is not a jump."""
    dt = row["t_abs"] - prev["t_abs"]
    if dt < 0:
        return True                                   # new session clock
    dd = row["dist"] - prev["dist"]
    could = max(prev["speed"], row["speed"]) / 3.6 * dt * 1.5 + 30
    if -10 <= dd <= could:
        return False
    if length is None:
        return not (dd < 0 and row["dist"] < 100)
    # over the line, forwards or rolling back; 60 m covers iRacing's rounded track length
    return not (-60 <= dd + length <= could + 60 or abs(dd - length) <= 60)


def after_line(rows: list[dict]) -> list[dict]:
    """Drop samples from before the start/finish line, so distance only rises."""
    d = np.array([r["dist"] for r in rows])
    if len(d) < 2:
        return rows
    back = np.nonzero(np.diff(d) < -0.5 * d.max())[0]
    return rows[int(back[-1]) + 1:] if back.size else rows


def as_lap(rows: list[dict]) -> pd.DataFrame:
    """Raw samples as a lap table with every optional column present."""
    df = pd.DataFrame(rows)
    df["t"] = df["t_abs"] - df["t_abs"].iloc[0]
    for c in ("rpm", "lat", "lon", "surface", "surface_material", "incidents", "abs"):
        if c not in df:
            df[c] = np.nan
    return df


def features(seg: pd.DataFrame) -> dict:
    f = corner_features(seg)
    try:
        from label_app import extra_features          # turn-in, lift, unwind, pickup to full
        f.update(extra_features(seg, {}))
    except Exception:
        pass
    return f


def had_incident(lap: pd.DataFrame, a: float, b: float) -> bool:
    return any(a <= e["start_m"] <= b for e in incident_events(lap))


class FocusMode:
    def __init__(self, session):
        self.s = session
        self.S = {**DEFAULTS, **session.cl.get("focus", {})}
        self.lock = threading.RLock()                 # window, sampling loop and lap worker all call in
        self.tried: dict[str, list[dict]] = {}        # corner -> this session's drill runs (kept if you come back)
        self.stop()

    # ------------------------------------------------------------ choosing a corner

    def laps_needed(self) -> int:
        return max(int(self.S["min_laps"]) - len(self.s._counted()), 0)

    def _finish_m(self, laps: dict, c: dict) -> float:
        """Where a try's clock stops: the corner's end (the next braking point), but no more than
        300 m past full throttle, so a long straight doesn't have to be driven every try."""
        full = [corner_features(segment(l, c["start_m"], c["end_m"]))["full_throttle_m"] for l in laps.values()]
        full = [x for x in full if x == x]
        end = c["start_m"] + float(np.median(full)) + float(self.S["finish_after_full_m"]) if full else c["end_m"]
        length = min(float(l["dist"].iloc[-1]) for l in laps.values())
        return float(min(end, c["end_m"], length - 20))

    def _runs(self, laps: dict, a: float, fin: float) -> list[dict]:
        out = []
        for k, lap in list(laps.items()):
            if self.s.spoiled_at(k, a, fin) or any(g0 <= fin and g1 >= a for g0, g1 in self.s.gaps.get(k, [])):
                continue
            out.append({"lap": k, "time": segment_time(lap, a, fin)})
        return out

    def _target(self, times: list[float]) -> float:
        return float(np.mean(sorted(times)[:int(self.S["best_of"])]))

    def choices(self) -> list[dict]:
        """Every corner with what helps you pick, most time to gain first."""
        laps = self.s._counted()
        out = []
        for c in self.s.corners(laps):
            a = max(c["start_m"], 5.0)
            fin = self._finish_m(laps, c)
            ts = [r["time"] for r in self._runs(laps, a, fin)]
            if len(ts) < int(self.S["best_of"]):
                continue
            target = self._target(ts)
            on = sum(t <= target + self.S["tolerance_s"] for t in ts)
            out.append({"corner": c["name"], "gain_s": round(max(float(np.median(ts)) - target, 0.0), 3),
                        "on_target": on, "laps": len(ts)})
        return sorted(out, key=lambda r: -r["gain_s"])

    # ------------------------------------------------------------ on / off

    @property
    def on(self) -> bool:
        return self.corner is not None

    def stop(self) -> None:
        with self.lock:
            self.corner = None
            self.step = ""
            self.view: dict = {}
            self.from_reset = self.armed = False
            self.prev_dist = None
            self.driven = 0.0                         # meters since the last reset
            self.runup = False                        # out-lap: the next pass doesn't count (prove)
            self.passes: list[dict] = []              # prove: {"ok": None until judged, "earned": full lap driven}

    def reset_tally(self) -> None:
        """Start the count again for this step; after 'proved', drill it again."""
        with self.lock:
            if not self.on or self.step == "save":
                return
            if self.step == "done":
                self.step = "drill"
            self.recent, self.passes, self.last = [], [], {}
            self._draw()

    def start(self, corner: str) -> bool:
        with self.lock:
            laps = self.s._counted()
            c = next((c for c in self.s.corners(laps) if c["name"] == corner), None)
            if c is None:
                return False
            a, fin = max(float(c["start_m"]), 5.0), self._finish_m(laps, c)
            runs = self._runs(laps, a, fin)
            if len(runs) < int(self.S["best_of"]):
                return False
            for r in runs:
                r["feats"] = features(segment(laps[r["lap"]], a, fin))
            old = self.tried.setdefault(corner, [])
            old = [r for r in old if (r["a"], r["fin"]) == (a, fin)]   # corner limits moved: not comparable
            self.stop()
            self.a, self.fin, self.runs = a, fin, runs + old
            self.length = float(np.median([l["dist"].iloc[-1] for l in laps.values()]))
            fast = sorted(runs, key=lambda r: r["time"])[:int(self.S["best_of"])]
            self.fast_laps = [laps[r["lap"]] for r in fast]
            self._set_target()
            self.save_m, self.save_before_m = self._save_point(self.fast_laps[0])
            self.recent: list[bool] = []              # the last tries, True = hit
            self.last: dict = {}
            self.warn = ""
            self.step, self.corner = "save", corner
            self._draw()
            return True

    def _set_target(self) -> None:
        best = sorted(self.runs, key=lambda r: r["time"])[:int(self.S["best_of"])]
        self.target = float(np.mean([r["time"] for r in best]))
        keys = {k for r in best for k in r["feats"]}
        self.ref_brakes = sum(r["feats"]["brake_on_m"] == r["feats"]["brake_on_m"] for r in best) > len(best) / 2
        self.ref = {k: float(np.nanmedian(v)) for k in keys
                    if (v := [r["feats"][k] for r in best if r["feats"].get(k) is not None
                              and r["feats"][k] == r["feats"][k]])}

    def _save_point(self, lap: pd.DataFrame) -> tuple[float, float]:
        """Where to save the reset point: about 4 s before the corner, flat out and straight.
        Looks a little further back first, then closer, then before the corner ahead of it. Returns (lap distance, meters before the corner)."""
        L = self.length
        d = np.concatenate([lap["dist"].values - L, lap["dist"].values])     # the lap before too: T1 needs it
        T = float(lap["t"].iloc[-1] - lap["t"].iloc[0])
        t = np.concatenate([lap["t"].values - T, lap["t"].values])
        calm = np.tile((lap["throttle"].values >= 0.95) & (np.abs(lap["steer"].values) < 15), 2)
        t_a, lead = float(np.interp(self.a, d, t)), float(self.S["save_lead_s"])
        for s in [*np.arange(lead, 6, 0.25), *np.arange(lead, MIN_LEAD_S, -0.25), *np.arange(6, 12, 0.25)]:
            i = min(int(np.searchsorted(t, t_a - s)), len(d) - 1)
            if calm[i]:
                break
        else:
            i = int(np.searchsorted(t, t_a - lead))
        return float(d[i] % L), float(self.a - d[i])

    # ------------------------------------------------------------ live, every sample

    def on_reset(self, row: dict) -> None:
        """The car was put back at the reset point. Checks the point is usable."""
        with self.lock:
            if not self.on:
                return
            self.from_reset, self.armed, self.prev_dist, self.driven = True, False, None, 0.0
            if self.step == "prove":
                self._drop_unearned()
                self.runup = False
                self._draw()
            if self.step not in ("save", "drill"):
                return
            self.step = "drill"
            v = max(row["speed"], 30.0) / 3.6
            usual = float(np.median([np.interp(row["dist"], l["dist"], l["speed"]) for l in self.fast_laps]))
            off = row["speed"] - usual
            self.warn = ""
            if self.a - MIN_LEAD_S * v < row["dist"] <= self.fin:
                self.warn = "Reset point is too late. Save it earlier."
            elif abs(off) > self.S["reset_speed_kmh"]:
                self.warn = f"Reset point is {abs(off):.0f} km/h {'slow' if off < 0 else 'fast'}. Save it again."
            self._draw()

    def on_break(self) -> None:
        """Pits, tow, left the car: whatever was being driven doesn't count."""
        with self.lock:
            self.from_reset = self.armed = False
            self.prev_dist, self.driven = None, 0.0
            if self.on and self.step == "prove":
                self._drop_unearned()
                self.runup = True                     # out-lap
                self._draw()

    def _drop_unearned(self) -> None:
        """A pass only counts as part of a full lap: reset before that and it's dropped."""
        self.passes = [p for p in self.passes if p["earned"]]

    def live(self, dist: float, speed_kmh: float) -> bool:
        """Call for every sample. True once, when a drill try or a prove-it lap has just crossed the corner's finish."""
        with self.lock:
            if not self.on:
                return False
            prev, self.prev_dist = self.prev_dist, dist
            if self.step == "save":
                window = max(150.0, speed_kmh / 3.6 * 6)
                to_go = (self.save_m - dist) % self.length
                left = int(to_go // 25 + 1) * 25 if to_go <= window else 0 if self.length - to_go < 60 else None
                if left != self.view.get("left"):
                    self.view = {**self.view, "left": left, "window": int(window)}
                return False
            if prev is None:
                return False
            moved = (dist - prev) % self.length
            if moved > self.length / 2:               # standing still or rolling back
                return False
            self.driven += moved
            full_lap = self.driven >= 0.95 * self.length
            if self.step == "prove" and full_lap and any(not p["earned"] for p in self.passes):
                for p in self.passes:
                    p["earned"] = True
                self._settle()
            if (self.a - prev) % self.length <= moved:
                self.armed = True
            if not (self.armed and dist >= self.fin):
                return False
            self.armed = False
            first, self.from_reset = self.from_reset, False
            if self.step == "drill":
                return first                          # only the first pass after a reset is a try
            if self.step != "prove":
                return False
            if self.runup:
                self.runup = False
                self._draw()
                return False
            self.passes.append({"ok": None, "earned": full_lap})
            return True

    # ------------------------------------------------------------ results, off the sampling loop

    def try_done(self, rows: list[dict]) -> dict:
        """Time one try against the target. Returns what goes in tries.json."""
        with self.lock:
            if self.on and self.step == "prove":
                self._judge_pass(rows)
                return {}
            if not self.on or self.step != "drill":
                return {}
            raw = as_lap(after_line(rows))
            if raw["dist"].iloc[0] > self.a + 5 or raw["dist"].iloc[-1] < self.fin - 5:
                return {}
            res = {"focus_corner": self.corner, "start_m": round(self.a, 1), "finish_m": round(self.fin, 1),
                   "target_s": round(self.target, 3), "hit": None, "why": ""}
            if has_gap(raw, self.a, self.fin):
                self.last = {**res, "why": "Data gap. Not counted."}
                self._draw()
                return self.last
            lap = resample_by_distance(raw)
            t = segment_time(lap, self.a, self.fin)
            f = features(segment(lap, self.a, self.fin))
            bad = had_incident(lap, self.a, self.fin)
            res.update(time_s=round(t, 3), diff_s=round(t - self.target, 3),
                       hit=bool(t <= self.target + self.S["tolerance_s"] and not bad))
            if bad:
                res["why"] = "incident points"
            elif not res["hit"]:
                res["why"] = self._why(f)
            self.recent = (self.recent + [res["hit"]])[-int(self.S["last_tries"]):]
            if not bad:                               # a better average of your best 3 moves the target
                run = {"time": t, "feats": f, "a": self.a, "fin": self.fin}
                self.runs.append(run)
                self.tried[self.corner].append(run)
                before = self.target
                self._set_target()
                res["new_target"] = before - self.target >= 0.005
            self.last = res
            if sum(self.recent) >= int(self.S["need_hits"]):
                self.step, self.passes, self.last, self.warn, self.runup = "prove", [], {}, "", False
            self._draw()
            return res

    def _why(self, f: dict) -> str:
        """The first input in the corner outside your usual, against your best 3 runs, in words.
        None outside it: the one that differed most."""
        from label_app import FEATURES, phrase
        V = variance_settings()
        edge = float(V["outside_usual_x"])
        brakes = f["brake_on_m"] == f["brake_on_m"]
        if brakes != self.ref_brakes:                 # a light touch of the brake where your best runs only lift
            return "used the brake, your best runs didn't" if brakes else "didn't brake, your best runs did"
        skip = {"throttle_off_m", "lift_to_brake_m"} - {lift_input(brakes, self.ref_brakes)}
        best = (0.5, "no clear input")                # tries sit closer together than laps: half your usual spread can matter
        for k in FIRST_FAULT:
            floor = (V.get("live_inputs") or {}).get(k)
            v, ref = f.get(k), self.ref.get(k)
            if k in skip or floor is None or v is None or ref is None or v != v:
                continue
            d = float(v) - ref
            spread = normal_spread([r["feats"].get(k) for r in self.runs], V) or 0.0
            if abs(d) < float(floor) or abs(d) > float((V.get("live_max_diff") or {}).get(k, math.inf)):
                continue
            x, words = abs(d) / max(spread, 1e-9), phrase(k, d, FEATURES[k][1])
            if x > edge:
                return words                          # outside your usual, and the first in the corner
            best = max(best, (x, words), key=lambda b: b[0])
        return best[1]

    def _judge_pass(self, rows: list[dict]) -> None:
        """Prove step: did the corner hold on this lap?"""
        p = next((p for p in self.passes if p["ok"] is None), None)
        if p is None:                                 # dropped or tally reset meanwhile
            return
        raw = as_lap(after_line(rows))
        if raw["dist"].iloc[0] > self.a + 5 or has_gap(raw, self.a, self.fin):
            self.passes.remove(p)
            self.last = {"why": "Data gap. Not counted."}
            self._draw()
            return
        lap = resample_by_distance(raw)
        t = segment_time(lap, self.a, self.fin)
        bad = had_incident(lap, self.a, self.fin)
        p["ok"] = bool(t <= self.target + self.S["tolerance_s"] and not bad)
        self.last = {"diff_s": round(t - self.target, 3), "hit": p["ok"],
                     "why": "" if p["ok"] else "incident points" if bad else self._why(features(segment(lap, self.a, self.fin)))}
        self._settle()

    def _settle(self) -> None:
        """Verdict once enough full laps are judged."""
        done = [p["ok"] for p in self.passes if p["earned"] and p["ok"] is not None]
        if len(done) >= int(self.S["prove_laps"]):
            if sum(done) >= int(self.S["prove_hits"]):
                self.step = "done"
            else:
                self.step, self.recent, self.passes, self.last = "drill", [], [], {}
                self.warn = f"Held in {sum(done)} of {len(done)} laps. Drill it again."
        self._draw()

    # ------------------------------------------------------------ what the window shows

    def _draw(self) -> None:
        v = {"corner": self.corner, "step": self.step, "last": self.last, "warn": self.warn, "left": None}
        if self.step == "save":
            v["before_m"] = int(round(self.save_before_m, -1))
        elif self.step == "drill":
            v["pills"], v["of"], v["need"] = list(self.recent), int(self.S["last_tries"]), int(self.S["need_hits"])
        else:
            v["runup"] = self.runup
            v["pills"], v["of"], v["need"] = [p["ok"] for p in self.passes if p["ok"] is not None], int(self.S["prove_laps"]), int(self.S["prove_hits"])
        self.view = v
