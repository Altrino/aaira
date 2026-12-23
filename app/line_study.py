"""My lines: every run you took through one corner, against your absolute fastest one. Used by the labeling
screen's "My lines" tab. Read-only: it never touches the sheets.

The question it answers is "I had one amazing run, how do I do that again?". So besides the lines, it lists
what the fastest run did differently from your usual run, and checks each difference against your OTHER runs:
if your faster runs also lean that way it's worth repeating, if only this run did it, it may have been luck.

A run is any unbroken stretch of recording that covers the whole corner: from full laps (*_lap*.csv), from the
good parts of laps you reset, and from practice tries (*_try*.csv, written by the driving app's Focus Mode).
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Callable

import numpy as np
import pandas as pd

from lap_tools import (OFF_TRACK, _xy, corner_features, excluded_laps, jump_rows, lap_offtrack_kind, line_features,
                       load_context, load_lap, lap_time, normal_spread, offtrack_policy, resample_by_distance, segment,
                       segment_time, too_fast)

END_SLACK_M = 3.0       # a lap's last sample can stop up to about a frame short of the line
LINE_KINK_M = 0.5       # GPS moving this far sideways within 1 m is a jump, not driving
LINE_STEP_M = 3.0       # ... or this far in any direction
LINE_FAR_M = 30.0       # a line this far from your fastest one isn't on the same road
MIN_RUNS = 8            # fewer other runs than this can't show a pattern
PATTERN_Z = 2.33        # how clear a pattern must be (about a 1 in 100 chance of being luck, per input)
FASTER_SHARE = 0.25     # "your next fastest runs" = this share of the others
TRIES = "tries.json"

# What you can do differently, in driving order: (smallest difference worth saying, biggest believable one,
# what to do when the fastest run is higher, when it is lower). Position differences are meters of track.
DO = {
    "throttle_off_m": (3, None, "Lift {a} m later", "Lift {a} m earlier"),
    "brake_on_m": (3, None, "Brake {a} m later", "Brake {a} m earlier"),
    "peak_brake": (0.05, None, "Brake harder, {a}% more pedal", "Brake softer, {a}% less pedal"),
    "turn_in_m": (5, 30, "Turn in {a} m later", "Turn in {a} m earlier"),
    "line_entry_m": (0.4, None, "Stay {a} m tighter at entry", "Stay {a} m wider at entry"),
    "brake_release_m": (5, None, "Release the brake more slowly, over {a} m more", "Release the brake quicker, over {a} m less"),
    "brake_off_m": (5, None, "Be off the brake {a} m later", "Be off the brake {a} m earlier"),
    "line_apex_m": (0.4, None, "Be {a} m tighter at the slowest point", "Be {a} m wider at the slowest point"),
    "min_throttle": (0.05, None, "Keep {a}% more throttle in the lift", "Lift {a}% deeper"),
    "throttle_on_m": (5, None, "Pick up the throttle {a} m later", "Pick up the throttle {a} m earlier"),
    "pickup_to_full_m": (5, None, "Take {a} m longer to reach full throttle", "Reach full throttle {a} m sooner after pickup"),
    "steer_unwind_m": (5, 40, "Unwind the steering {a} m later", "Unwind the steering {a} m earlier"),
    "line_exit_m": (0.4, None, "Finish {a} m tighter", "Finish {a} m wider"),
}
SPEEDS = ["entry_kmh", "min_kmh", "exit_kmh"]      # what came of it, not something to do


# ---------------------------------------------------------------- finding the runs

def lap_files(folder: Path) -> list[Path]:
    return sorted([*folder.glob("*_lap*.csv"), *folder.glob("*_try*.csv")])


def signature(folder: Path) -> tuple:
    """Changes when a lap or try is added or rewritten (GPS arrives after the session), so the page can stay open."""
    files = [*lap_files(folder), *(p for n in (TRIES, "lap_context.json", "experiments.json") if (p := folder / n).exists())]
    return tuple((p.name, p.stat().st_mtime_ns) for p in files)


def pieces(lap: pd.DataFrame) -> list[pd.DataFrame]:
    """A recording cut wherever the car was reset to another spot."""
    cuts = [0, *(i + 1 for i in jump_rows(lap)), len(lap)]
    return [lap.iloc[a:b].reset_index(drop=True) for a, b in zip(cuts, cuts[1:]) if b - a >= 10]


def holes(lap: pd.DataFrame, max_s: float = 0.5) -> list[tuple[float, float]]:
    """Where samples are missing for longer than max_s: (from, to) in meters."""
    d, i = lap["dist"].values, np.flatnonzero(np.diff(lap["t"].values) > max_s)
    return [(float(d[k]), float(d[k + 1])) for k in i]


def load_stretches(folder: Path) -> list[dict]:
    """Every unbroken stretch of one session, on the 1 m grid. kind: '' = counts toward your usual and your
    fastest; otherwise why it doesn't (warm-up, staged, incident)."""
    ctx, skip, policy = load_context(folder), excluded_laps(folder), offtrack_policy()
    try:
        tries = json.loads((folder / TRIES).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        tries = {}
    out, whole = [], {}
    for p in lap_files(folder):
        try:
            raw = load_lap(p)
        except Exception:  # noqa: BLE001   one unreadable lap shouldn't hide the rest
            continue
        is_try, c = "_try" in p.stem, {**ctx.get(p.stem, {}), **(tries.get(p.stem) or {})}
        parts = pieces(raw)
        kind = "warm-up" if c.get("warmup") else "staged mistake" if p.stem in skip else ""
        if not kind and len(parts) == 1 and ((c.get("incidents_added") or 0) > 0 or lap_offtrack_kind(c, policy) == "mistake"):
            kind = "incident"
        if len(parts) == 1 and not is_try and not c.get("reset"):
            whole[p.stem] = lap_time(raw)
        for i, part in enumerate(parts):
            out.append({"id": f"{p.stem}#{i}", "lap": p.stem, "try": is_try or len(parts) > 1, "kind": kind,
                        "parts": len(parts), "holes": holes(part), "grid": resample_by_distance(part)})
    odd = too_fast(whole)                                    # a reset the jump check missed: its times mean nothing
    return [s for s in out if s["lap"] not in odd]


def time_through(lap: pd.DataFrame, start_m: float, end_m: float) -> float:
    """Seconds through the corner, carried on at the last speed over the frame a lap may stop short of the line."""
    short = max(end_m - float(lap["dist"].iloc[-1]), 0.0)
    return segment_time(lap, start_m, end_m) + short / max(float(lap["speed"].iloc[-1]) / 3.6, 1.0)


def line_ok(seg: pd.DataFrame) -> bool:
    """False if this run has no GPS, or its GPS jumps inside the corner."""
    if len(seg) < 25 or seg[["lat", "lon"]].isna().any().any():
        return False
    d = np.diff(_xy(seg, float(seg["lat"].iloc[0]), float(seg["lon"].iloc[0])), axis=0)
    kink = np.abs(d[:-1, 0] * d[1:, 1] - d[:-1, 1] * d[1:, 0]) / np.maximum(np.hypot(*d[:-1].T), 0.5)
    return bool(np.hypot(*d.T).max() <= LINE_STEP_M and kink.max() <= LINE_KINK_M)


def runs_through(stretches: list[dict], c: dict) -> tuple[list[dict], int]:
    """Every run that covers the whole corner, and how many were left out for missing samples."""
    a, b, out, gaps = c["start_m"], c["end_m"], [], 0
    for s in stretches:
        g = s["grid"]
        if g["dist"].iloc[0] > a + 1 or g["dist"].iloc[-1] < b - END_SLACK_M:
            continue
        if any(x < b and y > a for x, y in s["holes"]):
            gaps += 1
            continue
        seg, kind = segment(g, a, b), s["kind"]
        inc = seg["incidents"].dropna()
        if not kind and s["parts"] > 1 and len(inc) and inc.iloc[-1] > inc.iloc[0]:
            kind = "incident"                                # in a lap with resets, only this corner's own incidents count
        out.append({**s, "seg": seg, "kind": kind, "time_s": time_through(g, a, b), "line": line_ok(seg),
                    "off": bool((seg["surface"] == OFF_TRACK).any())})
    good = [r["time_s"] for r in out if not r["kind"]]
    if len(good) >= 3:                                       # the sheets' rule for an obvious mistake
        med = float(np.median(good))
        limit = med + max(0.3, 5 * 1.4826 * float(np.median(np.abs(np.array(good) - med))))
        for r in out:
            if not r["kind"] and r["time_s"] > limit:
                r["kind"] = "big mistake"
    return out, gaps


# ---------------------------------------------------------------- what the fastest run did

def pattern(x: np.ndarray, times: np.ndarray) -> float:
    """Do your faster runs have more of this input (+) or less (-)? Rank correlation with speed, 0 if the
    pattern isn't clear enough to be more than luck, or there are too few runs."""
    ok = ~np.isnan(x)
    x, t = x[ok], times[ok]
    if len(x) < MIN_RUNS or np.ptp(x) == 0 or np.ptp(t) == 0:
        return 0.0
    r = -float(np.corrcoef(pd.Series(x).rank(), pd.Series(t).rank())[0, 1])
    return r if abs(r) >= PATTERN_Z / np.sqrt(len(x) - 1) else 0.0


def differences(runs: list[dict], best: dict) -> list[dict]:
    """The fastest run against the middle of your other normal runs, input by input.
    says: 'repeat' = your other faster runs lean the same way; 'once' = beyond your normal spread, but only
    this run shows it; 'against' = your faster runs lean the other way; '' = about what you always do."""
    others = [r for r in runs if not r["kind"] and r is not best]
    times = np.array([r["time_s"] for r in others])
    out = []
    for key, (small, big, more, less) in DO.items():
        x = np.array([r["f"].get(key, np.nan) for r in others], dtype=float)
        mine = best["f"].get(key, np.nan)
        ok = x[~np.isnan(x)]
        if mine != mine or len(ok) < max(3, len(others) / 2):       # you rarely do this here (e.g. no braking)
            continue
        usual = float(np.median(ok))
        d = float(mine - usual)
        if big and abs(d) > big:
            continue
        spread, lean = normal_spread(ok), pattern(x, times)
        says = ""
        if abs(d) >= small:
            says = "repeat" if lean * d > 0 else "once" if spread is not None and abs(d) > spread else ""
        if not says and lean * d < 0 and abs(d) >= small:
            says = "against"
        a = abs(d) * (100 if key in ("peak_brake", "min_throttle") else 1)
        out.append({"key": key, "do": (more if d > 0 else less).format(a=f"{a:.1f}" if key.startswith("line_") else f"{a:.0f}"),
                    "fast": float(mine), "usual": usual, "diff": d, "same": abs(d) < small, "says": says, "lean": lean})
    return out


def study(stretches: list[dict], c: dict, features: Callable[[pd.DataFrame, dict], dict],
          phases: Callable[[pd.DataFrame, pd.DataFrame, dict], list[dict]]) -> dict | None:
    """Everything about one corner. features(seg, fastest's features) and phases(seg, fastest seg, its features)
    come from the labeling screen, so both tabs measure the same way. None if no normal run covers the corner."""
    runs, gaps = runs_through(stretches, c)
    normal = [r for r in runs if not r["kind"]]
    if not normal:
        return None
    best = min(normal, key=lambda r: r["time_s"])
    ff = corner_features(best["seg"])
    for r in runs:
        r["f"] = features(r["seg"], ff)
        if r["line"] and best["line"]:
            line = line_features(r["seg"], best["seg"], ff["apex_m"])
            if abs(line["line_max_m"]) > LINE_FAR_M:
                r["line"] = False
            else:
                r["f"].update(line)
    others = [r for r in normal if r is not best]
    usual = float(np.median([r["time_s"] for r in others])) if others else None
    per = [phases(r["seg"], best["seg"], ff) for r in others]
    names = [p["name"] for p in per[0]] if per else []
    where = [{"name": n, "from_m": per[0][i]["from_m"], "to_m": per[0][i]["to_m"], "s": -float(np.median([p[i]["s"] for p in per]))}
             for i, n in enumerate(names) if all(len(p) == len(names) for p in per)]
    speeds = []
    for k in SPEEDS:
        x = [r["f"][k] for r in others]
        if x:
            sp, d = normal_spread(x), float(best["f"][k] - np.median(x))
            speeds.append({"key": k, "fast": float(best["f"][k]), "usual": float(np.median(x)), "diff": d,
                           "clear": sp is not None and abs(d) > max(sp, 1.0)})
    faster = sorted(others, key=lambda r: r["time_s"])[:max(3, round(len(others) * FASTER_SHARE))] if len(others) > 3 else []
    for r in runs:
        r["faster"] = any(r is f for f in faster)
    runs.sort(key=lambda r: r["time_s"])
    return {"runs": runs, "best": best, "usual_s": usual, "n_normal": len(normal), "gaps": gaps, "where": where,
            "speeds": speeds, "diffs": differences(runs, best)}


def sideways(run: pd.DataFrame, ref: pd.DataFrame, grid: np.ndarray) -> list:
    """How far left (+) or right (-) of the reference line a run was at each grid point, in meters; None outside it."""
    lat0, lon0 = float(ref["lat"].iloc[0]), float(ref["lon"].iloc[0])
    at = lambda lap: np.column_stack([np.interp(grid, lap["dist"], v, left=np.nan, right=np.nan) for v in _xy(lap, lat0, lon0).T])
    a, b = at(run), at(ref)
    h = np.gradient(b, axis=0)
    h /= np.maximum(np.linalg.norm(h, axis=1, keepdims=True), 1e-9)
    gap = a - b
    side = h[:, 0] * gap[:, 1] - h[:, 1] * gap[:, 0]
    return [None if x != x or abs(x) > LINE_FAR_M else round(float(x), 2) for x in side]
