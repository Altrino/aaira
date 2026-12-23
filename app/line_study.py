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
TRIES = "tries.json"
SLOW_S = 0.15          # a run this far over your usual, and this many normal spreads, is a bad run: left out
SLOW_SPREADS = 3       # ... stricter than the label sheets' obvious mistake (0.3 s, 5 spreads), which stay as they are
WAY_RUNS = 3            # a way through the corner needs at least this many runs; fewer are one-offs
WAY_MAX = 3
WAY_SHARE = 0.8         # ... and together the ways must cover at least this share of your runs
TURN_AFTER_M = 100      # compare lines until this far past full throttle: the straight after only waters it down
BEND_M = 40             # bend direction from heading change over this many meters
BEND_MIN = 0.05         # heading change (sine) below this = straight: keep the last bend's inside
WAY_GAP_M = 0.8         # two ways must be at least this far apart somewhere, on average
WAY_FIT = 0.25          # ... and their runs clearly closer to their own way than to the next (silhouette)
WAY_APART = 4.0         # ways are truly separate if somewhere the gap between them is this many times the spread within them
WAY_LUCK = 0.05         # a way is called faster only if shuffled times would do it less often than this
WAY_WORDS_M = 0.3       # smallest sideways difference worth putting in a way's name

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
    for _ in range(2):                                       # again without the worst ones, which hide the merely bad
        good = [r["time_s"] for r in out if not r["kind"]]
        if len(good) < 3:
            break
        med = float(np.median(good))
        limit = med + max(SLOW_S, SLOW_SPREADS * 1.4826 * float(np.median(np.abs(np.array(good) - med))))
        for r in out:
            if not r["kind"] and r["time_s"] > limit:
                r["kind"] = "too slow"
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


def _groups(X: np.ndarray, k_max: int) -> dict[int, list[list[int]]]:
    """Lines joined step by step, most alike first (Ward's method): {how many groups: the groups}."""
    groups, mean, out = [[i] for i in range(len(X))], [x for x in X], {}
    while len(groups) > 1:
        cost = lambda a, b: len(groups[a]) * len(groups[b]) / (len(groups[a]) + len(groups[b])) * ((mean[a] - mean[b]) ** 2).mean()
        a, b = min(((i, j) for i in range(len(groups)) for j in range(i)), key=lambda p: cost(*p))
        both = groups[a] + groups[b]
        keep = [i for i in range(len(groups)) if i not in (a, b)]
        groups, mean = [*(groups[i] for i in keep), both], [*(mean[i] for i in keep), X[both].mean(axis=0)]
        if len(groups) <= k_max:
            out[len(groups)] = groups
    return out


def _fit(X: np.ndarray, groups: list[list[int]]) -> float:
    """How well the runs fit their own group compared with the nearest other one: 1 = separate, 0 = no groups."""
    far = lambda i, g: np.sqrt(((X[g] - X[i]) ** 2).mean(axis=1)).mean()
    score = []
    for g in groups:
        for i in g:
            own, other = far(i, [j for j in g if j != i]), min(far(i, h) for h in groups if h is not g)
            score.append((other - own) / max(own, other, 1e-9))
    return float(np.mean(score))


def bend_side(xy: np.ndarray, step: float) -> np.ndarray:
    """Which side is the inside at each point of a line: +1 left, -1 right, held through straights."""
    h = np.gradient(xy, axis=0)
    h /= np.maximum(np.linalg.norm(h, axis=1, keepdims=True), 1e-9)
    w = int(BEND_M // step)
    if len(xy) <= w:
        return np.ones(len(xy))
    cross = h[:-w, 0] * h[w:, 1] - h[:-w, 1] * h[w:, 0]               # + = bending left
    bend = np.concatenate([np.full(w // 2, np.nan), cross, np.full(w - w // 2, np.nan)])
    clear = np.flatnonzero(np.abs(np.nan_to_num(bend)) > BEND_MIN)
    if not len(clear):
        return np.ones(len(xy))
    last = np.maximum(np.searchsorted(clear, np.arange(len(xy)), side="right") - 1, 0)
    return np.sign(bend[clear[last]])


def ways(runs: list[dict], best: dict, c: dict) -> dict | None:
    """Do your lines split into different ways through the corner, and is one faster? Groups runs by line only,
    never by time, so the times are a fair test. Marks each run with its way (None = a one-off or no line).
    No ways when the lines are all one way; None when there are too few to say."""
    pool = [r for r in runs if not r["kind"] and r["line"]]
    if not best["line"] or len(pool) < 2 * WAY_RUNS:
        return None
    full = corner_features(best["seg"])["full_throttle_m"]
    end = min(c["end_m"], c["start_m"] + full + TURN_AFTER_M) if full == full else c["end_m"]
    grid = np.arange(np.ceil(c["start_m"]), end, 5.0)
    X = np.array([[np.nan if v is None else v for v in sideways(r["grid"], best["grid"], grid)] for r in pool], dtype=float)
    seen = ~np.isnan(X).any(axis=0)
    if seen.sum() < 5:
        return None
    ref = _xy(best["grid"], float(best["seg"]["lat"].iloc[0]), float(best["seg"]["lon"].iloc[0]))
    inside = bend_side(np.column_stack([np.interp(grid, best["grid"]["dist"], v) for v in ref.T]), 5)[seen]      # +1 = left is inside
    X, at = X[:, seen], grid[seen] - c["start_m"]
    average = X.mean(axis=0)
    spread = float(np.median(np.percentile(np.abs(X - np.median(X, axis=0)), 80, axis=0)))
    found = None
    for groups in _groups(X, 3 * WAY_MAX).values():                       # the split the runs fit best
        real = [g for g in groups if len(g) >= WAY_RUNS]
        if not 2 <= len(real) <= WAY_MAX or sum(map(len, real)) < WAY_SHARE * len(pool):
            continue
        mid = [X[g].mean(axis=0) for g in real]
        apart = min(np.abs(a - b).max() for i, a in enumerate(mid) for b in mid[:i])
        fit = _fit(X, real)
        if apart >= WAY_GAP_M and fit >= WAY_FIT and (not found or fit > found[1]):
            found = (real, fit)
    if not found:
        return {"ways": [], "spread_m": spread, "n": len(pool)}
    real = found[0]
    mid = [X[g].mean(axis=0) for g in real]
    within = np.sqrt(np.mean([X[g].var(axis=0, ddof=1) for g in real], axis=0)) + 0.1                 # GPS is good to about 0.1 m
    separate = all((np.abs(a - b) / within).max() >= WAY_APART for i, a in enumerate(mid) for b in mid[:i])
    times = [np.array([pool[i]["time_s"] for i in g]) for g in real]
    order = sorted(range(len(real)), key=lambda n: float(np.median(times[n])))
    apex = corner_features(best["seg"])["apex_m"]
    zones = [("in", at < apex - 20), ("mid-corner", np.abs(at - apex) <= 20), ("out", at > apex + 20)]
    out = []
    for name, n in zip("ABCD", order):
        mine = [pool[i] for i in real[n]]
        for r in mine:
            r["way"] = name
        off, words = (X[real[n]].mean(axis=0) - average) * inside, []               # + = tighter than your average line
        for place, zone in zones:
            if zone.any():
                v = off[zone][np.argmax(np.abs(off[zone]))]
                words.append((abs(v), f"{abs(v):.1f} m {'tighter' if v > 0 else 'wider'} {place}"))
        top = sorted(words, reverse=True)[:2]                                        # the two places it differs most
        words = [w for w in words if w in top and w[0] >= WAY_WORDS_M]
        out.append({"name": name, "n": len(mine), "best_s": float(times[n].min()), "usual_s": float(np.median(times[n])),
                    "words": ", ".join(w for _, w in words) or "close to your average line", "has_best": any(r is best for r in mine),
                    "min_kmh": float(np.median([r["f"]["min_kmh"] for r in mine])),
                    "parts": [float(np.median([r["parts_s"][i] for r in mine])) for i in range(len(best["parts_s"]))]})
    # is the quickest way quicker than each other one, or could shuffled times look like this too?
    rng, clear = np.random.default_rng(0), True
    for n in order[1:]:
        a, b = times[order[0]], times[n]
        both, real_gap = np.concatenate([a, b]), float(np.median(b) - np.median(a))
        luck = [(lambda x: np.median(x[len(a):]) - np.median(x[:len(a)]))(rng.permutation(both)) for _ in range(1000)]
        clear = clear and float(np.mean(np.abs(luck) >= real_gap)) < WAY_LUCK
    return {"ways": out, "spread_m": spread, "n": len(pool), "separate": bool(separate), "clear": bool(clear), "one_offs": len(pool) - sum(map(len, real))}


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
    for r in normal:
        r["phases"] = phases(r["seg"], best["seg"], ff)
        r["parts_s"] = [p["s"] for p in r["phases"]]
    per = [r["phases"] for r in others]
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
    for r in runs:
        r["way"] = None
    runs.sort(key=lambda r: r["time_s"])
    split = ways(runs, best, c)
    return {"split": split, "part_names": [p["name"] for p in best["phases"]], "runs": runs, "best": best, "usual_s": usual, "n_normal": len(normal), "gaps": gaps, "where": where,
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
