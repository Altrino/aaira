"""Your driver profile: who you are as a driver, from every track and car together. Used by the labeling screen's
"Profile" tab, which reads like a funnel: an introduction first, then the numbers, then the details (Albert, Dec 26).
Single corners don't belong here: Case study and My lines do that.

Built from the laps alone, by plain code: no AI, and no labels in any score. Labels only appear as "what you name most".

Strengths and weaknesses are followed over time, one point per session (FOLLOWED). The main ones:
  pace_pct       your usual corner time as a share of your best: 100 = every run is your best. "Best" = the best you'd
                 expect in 8 runs, so a long session doesn't look worse just because it had more chances at one great run.
  clean_pct      corner runs without a big loss (0.3 s over your usual, or an incident).
  small_s        what a run without a big loss gives away to your best.
  braking_s ...  what missing each of the six parts of the Ethos costs you, per 10 corners.

A low min speed is a result, not a cause (Albert, Dec 26). So your lowest min speed runs are split by what the car did
at the slowest point: overslowed (about the usual arc, less grip used) or a tighter arc (which needs a lower speed).
And "you lose time when min speed is low" is true for everyone, so the page never offers it as a finding: it says what
came before, by comparing how often each input was unusual in those runs and in all your other runs.

Each session is measured once and kept in pilot\\driver_profile.json, so the history survives deleted laps.
"""
from __future__ import annotations

import json
import re
from datetime import date, datetime, timedelta
from math import comb, erf, sqrt
from pathlib import Path

import numpy as np
import pandas as pd

import line_study as ls
from case_study import driven_at, full_lap_time, group_of, reference_laps
from lap_tools import GRIP_FULL_THROTTLE, PEDAL_ON, _smooth_g, _xy, corner_features, grip_limit, grip_use, segment_time, turn_in, variance_settings, without_g

VERSION = 4            # raise it when a measurement changes: every session is then measured again
STORE = "driver_profile.json"
MIN_RUNS = 8           # runs a corner needs in one session before it counts
BIG_S = 0.3            # over your usual by this much = a big loss (same as the label sheets' "easy win")
CAP_S = 1.0            # one spin counts as this much at most, or it would drown everything else
EDGE = 0.2             # "a lot more / less than usual" = the outer fifth of your runs on each side
NEAR = 12              # samples (about 1 m each) either side of the slowest point for the arc and the grip there
MOSTLY = 2 / 3         # a drop in min speed is put down to one reason when that explains at least this share of it
MIN_CORNERS = 8        # corners needed before an input is judged
SURE = 2.5             # a cost counts as clear when it is this many standard errors above zero
MIN_REPEATS = 5        # sessions needed, beyond one per window, to know how much sessions normally differ
MOVED = 3              # standard errors a change must beat: about 2 in 100 by luck, since the page is looked at often
WARM_LAPS = 3          # your first counted laps, compared with the rest of the session
LIFTED = 0.1           # throttle eased by more than this after picking it up = you had to lift again
RECENT = 3             # by session, this many newest ones are compared with all before

# input -> (name, "a lot less" in words, "a lot more" in words)
INPUTS = {
    "brake_on_m": ("Brake point", "Too early", "Too late"),
    "peak_brake": ("Brake pressure", "Too light", "Too hard"),
    "brake_off_m": ("End of brake release", "Too early", "Too late"),
    "throttle_on_m": ("Throttle pickup", "Too early", "Too late"),
}
KEEP = [*INPUTS, "min_kmh", "entry_kmh", "throttle_lift", "full_throttle_m", "grip_entry_pct", "grip_exit_pct"]
MEASURED = 8           # raise when a run gets new numbers: sessions still on disk are measured again, deleted ones keep what they have
TRAIL_M = 15           # meters needed from turn-in to the slowest point, with the brakes on, to judge trail braking
OUT_MIN_M = 15         # the way out is read over at least this many meters
GENTLE_G = (0.25, 0.7) # cornering this easy shows how much steering the path alone needs, before the tires slip
FIT = 0.7              # and steering must follow the path at least this well (correlation), or slip is left out
OUT_M = 50             # meters after the slowest point where the way out is read
SLIDE_DPS = 8.0        # turning this much faster (deg/s) than sideways grip explains = sliding (an estimate: laps have no tire slip)
SLIDE_THROTTLE = 0.2   # throttle above this = the slide happened on the power
ARC = ("arc_m", "grip_g")
_SAME = variance_settings()
FAR = _SAME["normal_spread_sigmas"] * _SAME["outside_usual_x"]      # "too much" = more than this many usual spreads. One rule for every measure here, the
                                                                    # labeling page and the driving app: variance_settings.json (Albert, Dec 28)
SMALLEST = {"brake_on_m": 1, "peak_brake": 0.01, "brake_off_m": 1, "brake_sum": 0.3, "entry_kmh": 0.5, "arc_m": 0.5}     # below this, a normal spread is just rounding

# the label study's root mistakes (Dec 22): what your own cause labels say, grouped
ROOTS = {
    "Slowed too much": {("brake_point", "early"), ("brake_pressure", "more"), ("brake_release", "late"), ("lift", "early"), ("lift", "more")},
    "Arrived too hot": {("brake_point", "late"), ("brake_pressure", "less"), ("brake_release", "early"), ("lift", "late"), ("lift", "less")},
    "Line": {("line", "tighter"), ("line", "wider"), ("apex_position", "early"), ("apex_position", "late")},
}


def root_of(cause: str, direction: str) -> str:
    return next((k for k, v in ROOTS.items() if (cause, direction) in v), "Other")


def car_of(session: str) -> str:
    g = group_of(session)
    return g.split("_", 1)[1] if "_" in g else ""


# ---------------------------------------------------------------- which laps may be compared
# One rule for the whole app: same track, same car, same iRacing season (Albert, Dec 27). Case study and My lines use it too.
# The profile's own grades never compare times across sessions, so they aren't affected.

# The day each season's update came out, from iRacing's release notes: cars, tires and tracks can change with it.
SEASON_STARTS = {"2025-12-09": "2026-S1", "2026-03-10": "2026-S2", "2026-06-09": "2026-S3", "2026-09-09": "2026-S4", "2026-12-08": "2027-S1"}


def season_on(day: str) -> str:
    """The iRacing season of a day ('2026-12-22' -> '2027-S1'). Outside the list: updates come on the second Tuesday
    of March, June, September and December, give or take a day."""
    newest = max(SEASON_STARTS)
    if min(SEASON_STARTS) <= day <= f"{newest[:4]}-12-31":
        return SEASON_STARTS[max(d for d in SEASON_STARTS if d <= day)]
    d, begun = date.fromisoformat(day), 0
    for i, month in enumerate((3, 6, 9, 12), 1):
        first = date(d.year, month, 1)
        if d >= first + timedelta(days=(1 - first.weekday()) % 7 + 7):
            begun = i
    return f"{d.year + 1}-S1" if begun == 4 else f"{d.year}-S{begun + 1}"


def comparable_group(session: str) -> str:
    """'<track>_<car>_<season>': only sessions with the same one may be compared."""
    day = driven_at(session)[:10]
    return f"{group_of(session)}_{season_on(day)}" if day else group_of(session)


def comparable_outside(root: Path, sessions: list[str]) -> list[dict]:
    """Outside laps (a pro, Garage 61) that may be compared with these sessions of one comparable_group. They carry no
    driving date, so each counts for the season you added it in."""
    season = comparable_group(sessions[0]).removeprefix(group_of(sessions[0])).strip("_")
    added = lambda r: date.fromtimestamp((root / r["id"]).stat().st_mtime).isoformat()
    return [r for r in reference_laps(root, group_of(sessions[0])) if not season or season_on(added(r)) == season]


# ---------------------------------------------------------------- one session

def brake_sum(seg, slowest_m: float) -> float:
    """All the braking up to the slowest point: pedal x distance, in meters of full pedal."""
    d = seg["dist"].values - seg["dist"].values[0]
    on = d <= slowest_m
    return round(float(np.nansum(seg["brake"].values[on] * np.gradient(d)[on])), 2)

def slides(seg) -> dict:
    """Meters where the car turns faster than its sideways grip explains (yaw rate = sideways acceleration / speed): in all,
    and split by the pedal: before you are on the throttle (over-rotating on the way in) and on it."""
    v = np.maximum(seg["speed"].values / 3.6, 5)
    on = np.abs(seg["yaw_rate"].values) - np.degrees(np.abs(seg["lat_g"].values) * 9.81 / v) > SLIDE_DPS
    power = seg["throttle"].values > SLIDE_THROTTLE
    return {"slide_m": int(on.sum()), "slide_in_m": int((on & ~power).sum()), "slide_power_m": int((on & power).sum())}


def abs_m(seg) -> int | None:
    """Meters braked with ABS on. None when the lap didn't record ABS."""
    if "abs" not in seg or seg["abs"].isna().mean() > 0.1:
        return None
    return int(((seg["abs"].values > 0.5) & (seg["brake"].values > PEDAL_ON)).sum())


def path_m(seg) -> float | None:
    """How far the car really drove through the corner, from GPS."""
    if not ls.line_ok(seg):
        return None
    return round(float(np.hypot(*np.diff(_xy(seg, float(seg["lat"].iloc[0]), float(seg["lon"].iloc[0])), axis=0).T).sum()), 2)


def inside_m(seg, ref, out_m: int) -> float | None:
    """How much closer to the inside than ref this run was, from GPS: out_m after ref's slowest point (or at the corner's end
    if that comes first). Above 0 = closer to the inside, below 0 = wider. It says nothing about the track edge."""
    i = int(np.argmin(ref["speed"].values))
    at = min(i + out_m, len(ref) - 6)
    if at < max(5, i + out_m / 2) or not ls.line_ok(seg) or not ls.line_ok(ref):
        return None
    turn = np.nanmean(ref["yaw_rate"].values[max(0, i - NEAR):i + NEAR + 1].astype(float))    # above 0 = a left turn, as sideways()
    gap = [x for x in ls.sideways(seg, ref, ref["dist"].values[at - 5:at + 6]) if x is not None]
    return round(float(np.mean(gap) * np.sign(turn)), 2) if gap and np.isfinite(turn) else None


def smooth(x) -> np.ndarray:
    return pd.Series(np.asarray(x, dtype=float)).rolling(9, center=True, min_periods=1).mean().values


def steer_needed(laps) -> float | None:
    """Steering per unit of path curvature (yaw rate / speed) for this car, from the session's gentle cornering, where the
    tires hardly slip. None when steering doesn't follow the path well enough there to tell."""
    bend = np.concatenate([smooth(q["yaw_rate"]) / np.maximum(q["speed"].values / 3.6, 5) for q in laps] or [[]])
    steer = np.concatenate([smooth(q["steer"]) for q in laps] or [[]])
    g = np.concatenate([_smooth_g(q)[0] for q in laps] or [[]])
    ok = (g > GENTLE_G[0]) & (g < GENTLE_G[1]) & np.isfinite(bend + steer)
    if ok.sum() < 200 or abs(np.corrcoef(bend[ok], steer[ok])[0, 1]) < FIT:
        return None
    return float((bend[ok] * steer[ok]).sum() / (bend[ok] ** 2).sum())


def front_slip(seg, needed: float) -> np.ndarray:
    """Steering beyond what the car's path needs: how hard the front tires are worked. More of it for the same turn =
    understeer, less = they had more to give, or the rear is sliding. An estimate: the laps have no tire slip."""
    yaw = smooth(seg["yaw_rate"])
    return (smooth(seg["steer"]) - needed * yaw / np.maximum(seg["speed"].values / 3.6, 5)) * np.sign(needed)


def grip_parts(seg, ref, limit: dict, needed: float | None) -> dict:
    """Both parts of the corner where grip is shared, read at the same places on the track for every run: trail braking (ref's
    turn-in to its slowest point) and the way out (from there to ref's full throttle). For each: the grip used (%), how hard
    the front tires were worked (front_slip) and the pedal. Also the speed you turn in with. None where it can't be told."""
    out = dict.fromkeys(("turn_in_kmh", "grip_trail_pct", "slip_trail", "brake_trail", "grip_out_pct", "slip_out", "throttle_out"))
    d, slowest = ref["dist"].values, int(np.argmin(ref["speed"].values))
    at = turn_in(d - d[0], ref["steer"].values, ref["yaw_rate"].values, slowest)
    trail = at is not None and slowest - at >= TRAIL_M
    if trail:
        out["turn_in_kmh"] = round(float(np.interp(d[0] + at, seg["dist"].values, seg["speed"].values)), 2)
    if not limit or not limit.get("g"):
        return out
    full = np.flatnonzero(ref["throttle"].values[slowest:] >= GRIP_FULL_THROTTLE)
    end = min(max(slowest + (int(full[0]) if full.size else OUT_M), slowest + OUT_MIN_M), len(d) - 1)
    turn = np.sign(np.nanmean(ref["yaw_rate"].values[int(at) if trail else slowest:end + 1].astype(float)))
    used, slip = grip_use(seg, limit), None if needed is None else turn * front_slip(seg, needed)
    spans = {"trail": (int(at), slowest, "brake")} if trail and (ref["brake"].values[int(at):slowest] > PEDAL_ON).any() else {}
    if end - slowest >= OUT_MIN_M:
        spans["out"] = (slowest, end, "throttle")
    for name, (a, b, pedal) in spans.items():
        read = lambda v: np.interp(d[a:b + 1], seg["dist"].values, v)
        u = read(used)
        if np.isfinite(u).mean() <= 0.9:
            continue
        out[f"grip_{name}_pct"] = round(100 * float(np.nanmean(u)), 1)
        out[f"{pedal}_{name}"] = round(float(np.nanmean(read(seg[pedal].values))), 4)
        if slip is not None and np.isfinite(read(slip)).all():
            out[f"slip_{name}"] = round(float(read(slip).mean()), 3)
    return out


def at_slowest(seg) -> dict:
    """The arc you drove (m) and the cornering grip you used (g) around the slowest point. From speed and yaw rate:
    speed squared = arc x grip, so a lower min speed is always a tighter arc, less grip, or both."""
    v, yaw = seg["speed"].values / 3.6, np.abs(np.radians(seg["yaw_rate"].values.astype(float)))
    i = int(np.argmin(v))
    v, yaw = v[max(0, i - NEAR):i + NEAR + 1].mean(), yaw[max(0, i - NEAR):i + NEAR + 1].mean()
    if not yaw > 0.02:                                    # nearly straight, or no yaw recorded
        return dict.fromkeys(ARC)
    return {"arc_m": round(float(v / yaw), 2), "grip_g": round(float(v * yaw / 9.80665), 4)}


def measure(folder: Path, corners: list[dict], length_m: float) -> dict:
    """Every normal run through every corner of one session. Warm-up laps, staged mistakes and reset practice are
    left out: they say nothing about how you usually drive."""
    stretches = [s for s in ls.load_stretches(folder) if not s["try"] and not s["kind"]]
    out = []
    laps = {s["id"]: without_g(s["grid"], s["bad"]) for s in stretches}
    needed = steer_needed([g for g in laps.values() if g["lat_g"].notna().any()])
    whole_track = grip_limit(laps)                         # the most grip you showed: per corner below, this where a corner has too little
    for c in corners:
        limit = grip_limit(laps, c["start_m"], c["end_m"], fallback=whole_track)
        runs, found = [], ls.runs_through(stretches, c)[0]
        clean = [r for r in found if r["kind"] != "incident"]
        if not clean:
            continue
        ref = min(clean, key=lambda r: r["time_s"])["seg"]
        ff = corner_features(ref)     # your fastest run sets where entry, middle and exit are
        mid_m = c["start_m"] + ff["apex_m"]
        exit_m = c["start_m"] + ff["full_throttle_m"] if ff["full_throttle_m"] > ff["apex_m"] else mid_m
        for r in found:
            f, d = corner_features(r["seg"], limit), r["seg"]["dist"].values
            runs.append({"lap": r["lap"].rsplit("_lap", 1)[-1], "t": round(r["time_s"], 4), "incident": r["kind"] == "incident",
                         "t_in": round(segment_time(r["seg"], c["start_m"], mid_m), 4), "t_mid": round(segment_time(r["seg"], mid_m, exit_m), 4) if exit_m > mid_m + 2 else 0.0,
                         **{k: None if f.get(k) is None or np.isnan(f[k]) else round(float(f[k]), 3) for k in KEEP}, **at_slowest(r["seg"]), **grip_parts(r["seg"], ref, limit, needed),
                         **slides(r["seg"]), "abs_m": abs_m(r["seg"]), "path_m": path_m(r["seg"]), "exit_in_m": inside_m(r["seg"], ref, OUT_M), "slow_in_m": inside_m(r["seg"], ref, 0),
                         "exit_kmh": round(float(np.interp(exit_m, d, r["seg"]["speed"].values)), 2),
                         "brake_sum": brake_sum(r["seg"], f["apex_m"])})
        out.append({"name": c["name"], "start_m": c["start_m"], "end_m": c["end_m"], "runs": runs})
    whole = [full_lap_time(s["grid"], length_m) for s in stretches
             if s["parts"] == 1 and not s["bad"] and s["grid"]["dist"].iloc[0] < 50 and s["grid"]["dist"].iloc[-1] > length_m - 50]
    return {"corners": out, "laps": len({s["lap"] for s in stretches}), "length_m": length_m, "best_lap_s": round(min(whole), 3) if whole else None}


def find_corners(folder: Path) -> tuple[list[dict], float]:
    """Corners for a track and car without a label sheet, from the laps alone: the same finder the sheets use."""
    from make_label_sheets import auto_track
    whole = {s["lap"]: s["grid"] for s in ls.load_stretches(folder) if s["parts"] == 1 and not (s["try"] or s["kind"] or s["bad"])}
    whole = {k: g for k, g in whole.items() if g["dist"].iloc[0] < 50}
    if not whole:
        raise ValueError("no complete clean lap to find the corners on")
    longest = max(float(g["dist"].iloc[-1]) for g in whole.values())
    whole = {k: g for k, g in whole.items() if g["dist"].iloc[-1] > longest - 50}
    track = auto_track(whole, folder)
    return [{"name": c["name"], "start_m": c["start_m"], "end_m": c["end_m"]} for x in track["complexes"] for c in x["corners"]], longest


def load_store(root: Path) -> dict:
    """Your measured history. A file this version can't use is set aside, never overwritten: sessions whose laps are
    gone exist nowhere else, and the snapshots are made from it."""
    p, was = root / "pilot" / STORE, "unreadable"
    try:
        s = json.loads(p.read_text(encoding="utf-8"))
        if s.get("version") == VERSION:
            return s["sessions"]
        was = f"v{s.get('version')}"
    except OSError:
        return {}
    except (ValueError, KeyError, AttributeError):
        pass
    aside, n = p.with_name(f"{p.stem}_{was}_backup.json"), 2
    while aside.exists():
        aside, n = p.with_name(f"{p.stem}_{was}_backup_{n}.json"), n + 1
    p.replace(aside)
    return {}


def save_store(root: Path, sessions: dict) -> None:
    p = root / "pilot" / STORE
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps({"version": VERSION, "sessions": sessions}), encoding="utf-8")
    tmp.replace(p)


# ---------------------------------------------------------------- the numbers

def expected_best(times: np.ndarray, k: int = MIN_RUNS) -> float:
    """The best you'd expect in k runs drawn from these: fair between short and long sessions."""
    t, n = np.sort(times), len(times)
    return float(sum(t[i] * comb(n - 1 - i, k - 1) for i in range(n - k + 1)) / comb(n, k))


def spread(values: list) -> float | None:
    """The usual lap-to-lap variation, not thrown off by a few odd runs."""
    v = np.array([x for x in values if x is not None], dtype=float)
    return 1.4826 * float(np.median(np.abs(v - np.median(v)))) if len(v) >= MIN_RUNS else None


def corner_stats(c: dict) -> dict | None:
    """One corner in one session. None with too few runs."""
    clean = [r for r in c["runs"] if not r["incident"]]
    if len(clean) < MIN_RUNS:
        return None
    usual = float(np.median([r["t"] for r in clean]))
    ok = sorted((r for r in clean if r["t"] <= usual + BIG_S), key=lambda r: r["t"])
    if len(ok) < MIN_RUNS:
        return None
    usual, best = float(np.median([r["t"] for r in ok])), expected_best(np.array([r["t"] for r in ok]))
    third = max(3, round(len(ok) / 3))
    more = lambda f: float(np.mean([f(r) for r in ok[third:]]) - np.mean([f(r) for r in ok[:third]]))
    lost = lambda r: min(max(r["t"] - best, 0), CAP_S)
    bad = [r for r in c["runs"] if r["incident"] or r["t"] > usual + BIG_S]
    return {"n": len(c["runs"]), "big": len(bad), "usual": usual, "best": best,
            "lost_big": sum(map(lost, bad)), "lost_all": sum(map(lost, c["runs"])),
            "phases": [more(lambda r: r["t_in"]), more(lambda r: r["t_mid"]), more(lambda r: r["t"] - r["t_in"] - r["t_mid"])],
            "brake_m": spread([r["brake_on_m"] for r in ok]), "brake_pct": spread([r["peak_brake"] for r in ok]),
            "lifted": sum((r["throttle_lift"] or 0) > LIFTED for r in ok), "ok": len(ok),
            "by_lap": {r["lap"]: min(r["t"] - usual, CAP_S) for r in c["runs"]}}


def cold_start(stats: list[dict]) -> float | None:
    """Seconds per corner your first laps give away against the rest of the session."""
    laps: dict[int, list[float]] = {}
    for x in stats:
        for lap, v in x["by_lap"].items():
            laps.setdefault(int(lap), []).append(v)
    v = [float(np.mean(laps[k])) for k in sorted(laps)]
    return float(np.mean(v[:WARM_LAPS]) - np.median(v[WARM_LAPS:])) if len(v) >= MIN_RUNS else None


def edge_costs(c: dict, key: str) -> tuple[float | None, float | None]:
    """Seconds lost, against your other runs, when this input was in the lowest and in the highest fifth."""
    runs = [r for r in c["runs"] if not r["incident"] and r[key] is not None]
    if len(runs) < MIN_RUNS:
        return None, None
    x, t = np.array([r[key] for r in runs]), np.array([r["t"] for r in runs])
    t = np.minimum(t - np.median(t), CAP_S)
    lo, hi = np.quantile(x, [EDGE, 1 - EDGE])
    if lo >= hi:
        return None, None
    low, high = x <= lo, x >= hi
    mid = ~(low | high)
    if mid.sum() < 3:
        return None, None
    return float(t[low].mean() - t[mid].mean()), float(t[high].mean() - t[mid].mean())


def habits(corners: list[dict]) -> list[dict]:
    """What each input costs when you overdo it either way, averaged over every corner of every session."""
    out = []
    for key, (name, less, more) in INPUTS.items():
        pairs = [p for p in (edge_costs(c, key) for c in corners) if p[0] is not None]
        if len(pairs) < MIN_CORNERS:
            continue
        for side, word in ((0, less), (1, more)):
            v = np.array([p[side] for p in pairs])
            se = float(v.std(ddof=1) / np.sqrt(len(v)))
            out.append({"input": name, "key": key, "side": side, "word": word, "cost_s": float(v.mean()), "se": se,
                        "clear": bool(se > 0 and v.mean() > SURE * se), "agree": int((v > 0).sum()), "corners": len(v)})
    return out


def split_drop(run: dict, arc: float, grip: float) -> str:
    """Why this run's min speed is below normal: 'overslowed', 'tighter arc' or 'both'."""
    a, g = -np.log(run["arc_m"] / arc), -np.log(run["grip_g"] / grip)
    if a + g <= 0:
        return ""
    return "overslowed" if g / (a + g) >= MOSTLY else "tighter arc" if a / (a + g) >= MOSTLY else "both"


def flagged(c: dict) -> list[tuple[dict, dict]]:
    """Every clean run of one corner with what was unusual about it: more than FAR normal spreads from your usual. more_brake is the
    pedal used, not where it ended: braking later moves the release too, without being more braking. overbrake leaves out
    late runs: braking late forces the extra pedal, so the brake point is the mistake there (Albert, Dec 22 and 27)."""
    runs = [r for r in c["runs"] if not r["incident"] and r["arc_m"]]
    if len(runs) < MIN_RUNS:
        return []
    mid, wide = {}, {}
    for k, least in SMALLEST.items():
        v = [r[k] for r in runs if r[k] is not None]
        if len(v) >= MIN_RUNS:
            mid[k], wide[k] = float(np.median(v)), max(spread(v), least)
    cut, usual = np.quantile([r["min_kmh"] for r in runs], EDGE), float(np.median([r["t"] for r in runs]))
    grip = float(np.median([r["grip_g"] for r in runs]))
    out, exits = [], [r["exit_kmh"] for r in runs if r.get("exit_kmh") is not None]
    for r in runs:
        off = {k: (r[k] - mid[k]) / wide[k] for k in mid if r[k] is not None}
        now = {"low": r["min_kmh"] <= cut, "lost_s": min(r["t"] - usual, CAP_S), "why": split_drop(r, mid["arc_m"], grip),
               "tight": off["arc_m"] < -FAR, "slow_in": off["entry_kmh"] < -FAR,
               "exit_kmh": r["exit_kmh"] - float(np.median(exits)) if r.get("exit_kmh") is not None else None}
        if "brake_on_m" in off:
            now |= {"late": off["brake_on_m"] > FAR, "early": off["brake_on_m"] < -FAR, "more_brake": max(off["peak_brake"], off["brake_sum"]) > FAR}
            now["overbrake"] = now["more_brake"] and not now["late"]
        out.append((r, now))
    return out


def compare(a: list, b: list) -> dict | None:
    """How often something happened in one set of runs and in the others, in %, and whether that is more than luck."""
    if min(len(a), len(b)) < 30:
        return None
    a, b = np.array(a, dtype=float), np.array(b, dtype=float)
    se = float(np.sqrt(a.var() / len(a) + b.var() / len(b)))
    return {"pct": 100 * float(a.mean()), "other_pct": 100 * float(b.mean()), "runs": len(a), "did": int(a.sum()), "others": len(b), "others_did": int(b.sum()), "clear": bool(a.mean() - b.mean() > SURE * se)}


def low_min_speed(corners: list[dict]) -> dict:
    """Your lowest fifth of min speeds in each corner: what the car did there (reasons), what you did before it
    (causes: how often, against all your other runs)."""
    runs = [now for c in corners for _, now in flagged(c)]
    reasons = {k: sum(x["low"] and x["why"] == k for x in runs) for k in ("overslowed", "tighter arc", "both")}
    causes = {}
    for k in ("overbrake", "late", "early", "tight", "slow_in"):
        if (got := compare([x[k] for x in runs if x["low"] and k in x], [x[k] for x in runs if not x["low"] and k in x])):
            causes[k] = got
    return {"reasons": reasons, "causes": causes}


# The Driving Ethos's ways to lose time, in its order. The measures a bar shows: (what the lap records, the side that loses
# time or 0 for both, below this a normal spread is just rounding). Then other measures, shown on hover.
BRAKING = {"early": ("brake_on_m", -1, 1), "late": ("brake_on_m", 1, 1), "soft": ("peak_brake", -1, 0.01),
           "hard": ("peak_brake", 1, 0.01)}      # right brake point, as hard as the car needs (Albert, Dec 27): not where it left your min speed
ETHOS = {
    "braking": (BRAKING | {"early_light": None}, {"way_in": ("grip_entry_pct", -1, 1)}),
    "speed": ({"low": ("min_kmh", -1, 0.5)}, {"more": ("brake_sum", 1, 0.3), "held_brake": ("brake_off_m", 1, 2), "less": ("grip_g", -1, 0.02), "pickup": ("throttle_on_m", 1, 3)}),
    "unused": ({"trail": None, "way_out": None, "late_go": None}, {}),       # see COMBINED
    "overused": ({"pedal_in": None, "rotated": ("slide_in_m", 1, 3), "abs": ("abs_m", 1, 5), "pedal_out": None, "slid_power": ("slide_power_m", 1, 3)}, {}),
    "path": ({"tight": ("arc_m", -1, 0.5), "wide": ("slow_in_m", -1, 0.2), "wide_out": None, "no_room": None}, {"longer": ("path_m", 1, 0.3), "held": ("exit_in_m", 1, 0.2)}),
    "entry": ({"slow_in": ("turn_in_kmh", -1, 0.5)}, {}),
    "exit": ({"slow": ("exit_kmh", -1, 0.5)}, {"full": ("full_throttle_m", 1, 3)})}
# Grip (Albert, Dec 28): using it = being on the verge of under- or oversteer, also on a slower line. So less g than your fastest
# run is only unused grip when you also asked for less: the front tires worked less, or less pedal. Less g while the fronts
# worked harder with less brake on the trail (light) mostly starts at the brake point, so it counts there (early_light), and
# less g for more pedal is too much pedal. Fronts that only pushed a bit more count for neither: it costs no clear time, and the verge is
# where the grip is (Dec 28). Less g for the same ask counts for neither: the laps don't say why.
ASKED = {"short_in": ("grip_trail_pct", -1, 1), "easy_in": ("slip_trail", -1, 0.5), "hard_in": ("slip_trail", 1, 0.5), "brake_less": ("brake_trail", -1, 0.01), "brake_more": ("brake_trail", 1, 0.01),
         "short_out": ("grip_out_pct", -1, 1), "easy_out": ("slip_out", -1, 0.5), "hard_out": ("slip_out", 1, 0.5), "throttle_less": ("throttle_out", -1, 0.01), "throttle_more": ("throttle_out", 1, 0.01),
         "later_go": ("throttle_on_m", 1, 3),
         "slid": ("slide_m", 1, 3), "lifted": ("throttle_lift", 1, LIFTED), "wide_exit": ("exit_in_m", -1, 0.2), "earlier": ("brake_on_m", -1, 1)}
COMBINED = {"trail": (("short_in", "easy_in", "hard_in", "brake_less", "slid"), lambda m: m["short_in"] & (m["easy_in"] | m["brake_less"]) & ~m["hard_in"] & ~m["slid"]),
            "way_out": (("short_out", "easy_out", "hard_out", "throttle_less", "slid"), lambda m: m["short_out"] & (m["easy_out"] | m["throttle_less"]) & ~m["hard_out"] & ~m["slid"]),
            # Late throttle is grip left on the way out (Ethos, point 3), unless the fronts already pushed or the car slid.
            "late_go": (("later_go", "hard_out", "slid"), lambda m: m["later_go"] & ~m["hard_out"] & ~m["slid"]),
            "light": (("short_in", "hard_in", "brake_less"), lambda m: m["short_in"] & m["hard_in"] & m["brake_less"]),
            # Braked early, came off the brake sooner to keep the speed, then needed more steering to make the turn: the brake point
            # decided the rest (Albert, Dec 28), so it counts there and not as past the grip.
            "early_light": (("light", "earlier"), lambda m: m["light"] & m["earlier"]),
            # wide on exit (Albert, Dec 28): you ended up wide there without being wide at the slowest point, or had to lift again to
            # avoid it. A lift with a slide is about grip instead.
            "wide_out": (("wide_exit", "wide"), lambda m: m["wide_exit"] & ~m["wide"]),
            "no_room": (("lifted", "slid_power"), lambda m: m["lifted"] & ~m["slid_power"]),
            "pedal_in": (("short_in", "easy_in", "hard_in", "brake_more"), lambda m: m["short_in"] & m["brake_more"] & ~m["easy_in"] & ~m["hard_in"]),
            "pedal_out": (("short_out", "easy_out", "hard_out", "throttle_more"), lambda m: m["short_out"] & m["throttle_more"] & ~m["easy_out"] & ~m["hard_out"])}
TOPS = (3, 5, 10, 20, 0)  # how many of your fastest runs in each corner to measure against the very fastest one (0 = all): you pick on the page
MIN_SHOWN = 20         # runs a track or car needs before it gets a number
GRADE_STEP = 0.5       # A = you miss about as often as normal, then one grade per this many times more often: a scale we chose, not a ranking
CARRIED = FAR          # arriving this many spreads off your usual speed belongs to the corner before (Albert's label rule, Dec 26)
CARRIED_KMH = 3.0      # and at least this much
GRADE_CORNERS = 15     # corners a grade needs: with 12, grades claimed 69% sure were right 57% of the time
MIN_TRACKS = 3         # fewer than this and the page may describe the track, not the driver


def gap_and_error(parts: list[tuple[float, int, str]]) -> tuple[float, float]:
    """parts: (points above your normal, runs, session) per corner. Returns the gap over all runs and its standard error.
    Runs in one corner share one fastest run, so the corner is the sample, not the run (counting runs made the error
    2 to 3 times too small). With 4 or more sessions it is also taken between sessions, and the larger one counts."""
    d, n = np.array([p[0] for p in parts]), np.array([p[1] for p in parts], dtype=float)
    gap = float((d * n).sum() / n.sum())
    miss, errors = (d - gap) * n, []
    for names in ([str(i) for i in range(len(parts))], [p[2] for p in parts]):
        sums: dict[str, float] = {}
        for name, m in zip(names, miss):
            sums[name] = sums.get(name, 0.0) + float(m)
        k = len(sums)
        if k >= 4:
            errors.append(sqrt(k / (k - 1) * sum(v * v for v in sums.values())) / float(n.sum()))
    return gap, max(errors, default=float("inf"))


def grade(gap: float, error: float, corners: int) -> dict:
    """A to E from how many times as often as normal you miss (gap = 1 minus that): A within half a step of it, then one step each. sure: the chance the
    true value has this grade. range: the grades it has 8 times in 10. No grade when the error is over one step."""
    below = -gap
    if corners < GRADE_CORNERS or not error <= GRADE_STEP:
        return {"grade": None}
    error = max(error, 0.03)
    at = lambda x: "ABCDE"[int(min(4, max(0, np.ceil((x - GRADE_STEP / 2) / GRADE_STEP))))]
    under = lambda x: 0.5 * (1 + erf((x - below) / error / sqrt(2)))
    i = "ABCDE".index(at(below))
    lo = 0.0 if i == 0 else under(GRADE_STEP * (i - 0.5))
    hi = 1.0 if i == 4 else under(GRADE_STEP * (i + 0.5))
    return {"grade": at(below), "sure": 100 * (hi - lo), "range": [at(below - 1.28 * error), at(below + 1.28 * error)]}


def left_out(runs: list[dict]) -> dict[str, list[dict]]:
    """The runs of one corner that say nothing about how you drive it, by reason (Albert, Dec 27). Warm-up laps, staged
    mistakes, resets and runs with missing data never get this far.
    incident: an incident, up to where your speed is back to normal, or the rest of the lap after contact.
    before: you arrived much slower or faster than usual, so the corner before (or a tow) decided it. Not when you were
            already braking at the start: that is this corner's own early braking.
    big: over 0.3 s slower than your usual: a spin, a save, traffic, a missed corner. Counted under big losses instead."""
    out = {"incident": [r for r in runs if r["incident"]], "before": [], "big": []}
    clean = [r for r in runs if not r["incident"]]
    if len(clean) < MIN_RUNS:
        return out
    usual, arrive = float(np.median([r["t"] for r in clean])), [r["entry_kmh"] for r in clean]
    mid, far = float(np.median(arrive)), max(CARRIED * spread(arrive), CARRIED_KMH)
    for r in clean:
        if r["t"] > usual + BIG_S:
            out["big"].append(r)
        elif abs(r["entry_kmh"] - mid) > far and not (r["brake_on_m"] is not None and r["brake_on_m"] < 5):
            out["before"].append(r)
    return out


def against_optimum(corners: list[dict], top: int, session: str = "") -> list[dict]:
    """One entry per corner: which of your top runs (0 = all of them) fell short of your optimum, your fastest run there, on
    every measure, and what came with it. The fastest run itself isn't counted. chance: how often a run falls short when
    the "optimum" is any run of yours instead, so your normal lap-to-lap variation."""
    out = []
    for c in corners:
        skip = {id(r) for rs in left_out(c["runs"]).values() for r in rs}
        runs = sorted((r for r in c["runs"] if id(r) not in skip and r["arc_m"] and "exit_kmh" in r), key=lambda r: r["t"])
        if len(runs) < max(MIN_RUNS, top):
            continue
        mine = slice(1, top or None)
        any_two = {}
        measures = {k: m for shown, extra in ETHOS.values() for k, m in {**shown, **extra}.items() if m} | ASKED
        for name, (key, side, least) in measures.items():
            v = np.array([np.nan if r.get(key) is None else r[key] for r in runs], dtype=float)
            ok = np.isfinite(v)
            if ok.all() or name in ("held", "wide", "wide_exit") and ok[0] and ok.mean() >= 0.8:      # a lap or two may lack GPS
                far = max(spread(list(v[ok])), least) * FAR
                any_two[name] = side * (v[None, :] - v[:, None]) > far          # every run against every other
        for name, (needs, rule) in COMBINED.items():
            if all(k in any_two for k in needs):
                any_two[name] = rule(any_two)
        if "late_go" in any_two:       # why was it late? Mostly because the brake came off later, or a wait of its own (Albert, Dec 28)
            go, off_at = (np.array([np.nan if r.get(k) is None else r[k] for r in runs], dtype=float) for k in ("throttle_on_m", "brake_off_m"))
            braked = (off_at[None, :] - off_at[:, None]) >= (go[None, :] - go[:, None]) / 2
            braked |= np.isfinite(off_at)[None, :] & ~np.isfinite(off_at)[:, None]        # braked where the other run didn't
            any_two |= {"held_on": any_two["late_go"] & braked, "waited": any_two["late_go"] & ~braked}
        off = {k: m[0][mine] for k, m in any_two.items()}
        others, got = ~np.eye(len(runs), dtype=bool), {}
        for kind, (shown, _) in ETHOS.items():
            if kind in ("path", "unused", "overused"):       # no GPS: the arc still counts; no trail braking: there is still a way out
                shown = [k for k in shown if k in off]
            shown = [k for k in shown if k in off or k != "early_light"]       # corners without trail braking have no such sign
            if shown and all(k in off for k in shown):
                got[kind] = np.any([off[k] for k in shown], axis=0), 1 - float(np.any([any_two[k] for k in shown], axis=0)[others].mean())
        out.append({"off": off, "got": got, "n": len(runs[mine]), "session": session, "name": c["name"], "best": runs[0], "runs": runs[mine],
                    "normal": {a: float(np.any(have, axis=0)[others].mean()) for a, (_, ks) in ACTIONS.items() if (have := [any_two[k] for k in ks if k in any_two])}})
    return out


# What came with a miss: name -> the measures that show it. For braking, the parts themselves.
CAME_WITH = {"braking": {"early": ["early", "early_light"], "late": ["late"], "pressure": ["soft", "hard"]},
             "speed": {"braked": ["more", "held_brake"], "arc": ["tight"]}, "unused": {"trail": ["trail"], "way_out": ["way_out", "late_go"]}, "overused": {"trail": ["pedal_in", "rotated", "abs"], "way_out": ["pedal_out", "slid_power"]},
             "path": {"wide": ["wide"], "held": ["held"], "out": ["wide_out", "no_room"]}, "entry": {"early": ["early"]}, "exit": {"low": ["low"]}}
# Use the grip and Stay within the grip are two ends of one scale (Albert, Dec 28), so both split into the way in and the way
# out. What the runs that missed did there:
SIGNS = {"unused": {"trail": ["easy_in", "brake_less"], "way_out": ["held_on", "waited", "easy_out", "throttle_less"]}, "overused": CAME_WITH["overused"]}
# Only named when nothing above came with it.
OTHERWISE = {"speed": {"grip": ["less"]}}


def ethos(corners: list[dict]) -> dict:
    """How often your top runs match your optimum, for each part of the Ethos, and for min speed: an outcome the page explains but doesn't grade. The runs that don't are split by what
    came with it: one thing, "both" for several, "none" when nothing measured did. match and the causes add up to 100."""
    out = {}
    for kind, (shown, extra) in ETHOS.items():
        here = [c for c in corners if kind in c["got"]]
        n = sum(c["n"] for c in here)
        if n < MIN_SHOWN:
            continue
        why: dict[str, float] = {}
        rest: dict[str, float] = {}                       # the same split for the runs that did match: only what they lack is telling
        for c in here:
            with_, else_ = ({w: np.any([c["off"].get(k, np.zeros(c["n"], bool)) for k in ks], axis=0) for w, ks in x.get(kind, {}).items()} for x in (CAME_WITH, OTHERWISE))
            for i, missed in enumerate(c["got"][kind][0]):
                on = [w for w, x in with_.items() if x[i]] or [w for w, x in else_.items() if x[i]]
                w, into = "none" if not on else "both" if len(on) > 1 else on[0], why if missed else rest
                into[w] = into.get(w, 0) + 100 / n
        also = {k: 100 * float(1 - np.concatenate(v).mean()) for k in {**extra, **(shown if len(shown) > 1 else {})} if (v := [c["off"][k] for c in here if k in c["off"]])}
        # what the runs that missed did, in each part of the corner
        signs = {}
        for part, names in SIGNS.get(kind, {}).items():
            hit = [np.any([c["off"][k] for k in CAME_WITH[kind][part] if k in c["off"]] or [np.zeros(c["n"], bool)], axis=0) for c in here]
            if (runs := int(sum(h.sum() for h in hit))) >= 30:
                signs[part] = {"n": runs, "did": {k: 100 * sum(int((c["off"][k] & h).sum()) for c, h in zip(here, hit) if k in c["off"]) / runs for k in names}}
        parts = [(float(c["got"][kind][0].mean()), 1 - c["got"][kind][1], c["n"], c["session"]) for c in here]        # missed, normally missed
        normal = sum(m * k for _, m, k, _ in parts) / n
        times = sum(m * k for m, _, k, _ in parts) / n / normal if normal > 0 else 1.0          # you miss this many times as often as normal
        error = gap_and_error([((m - times * u) / normal, k, s) for m, u, k, s in parts])[1] if normal > 0 else float("inf")
        _, points = gap_and_error([(100 * (u - m), k, s) for m, u, k, s in parts])
        out[kind] = {"match": 100 - sum(why.values()), "chance": 100 * sum(c["got"][kind][1] * c["n"] for c in here) / n, "n": n, "why": why, "rest": rest, "also": also, "signs": signs,
                     "gap": 1 - times, "error": error if np.isfinite(error) else None, "points": points if np.isfinite(points) else None, "corners": len(here), **grade(1 - times, error, len(here))}
    return out


def ethos_views(sessions: dict) -> dict:
    """For each number of top runs: the whole picture, then the same numbers for every track and car, newest first."""
    of = {"track": lambda s: group_of(s).split("_")[0], "car": car_of}
    size = {s: sum(len(c["runs"]) for c in x["corners"]) for s, x in sessions.items()}      # every run, used or not
    left = {"incident": 0, "before": 0, "big": 0}
    for x in sessions.values():
        for c in x["corners"]:
            for why, rs in left_out(c["runs"]).items():
                left[why] += len(rs)
    out = {}
    for top in TOPS:
        got = {s: against_optimum(sessions[s]["corners"], top, s) for s in sorted(sessions, key=driven_at, reverse=True)}
        by: dict[str, dict[str, list]] = {k: {} for k in of}
        for s, corners in got.items():
            for k, name in of.items():
                by[k].setdefault(name(s), []).extend(corners)
        out[top] = {"corners": sum(map(len, got.values())), "total": sum(size.values()), "left": left, "all": ethos([c for x in got.values() for c in x]),
                    "by": {k: [{"key": name, "n": sum(c["n"] for c in x), "total": sum(size[s] for s in size if of[k](s) == name), "match": {kind: [e["match"], e["chance"], e["points"]] for kind, e in ethos(x).items()}}
                               for name, x in parts.items() if x] for k, parts in by.items()}}
    return out


# What you can do about a miss: name -> (its part of the Ethos, the measures that show it). The headline, "What holds you back" and the
# coach's tips all come from these, against your fastest run like the grades (Albert, Dec 28).
ACTIONS = {"early": ("braking", ["early", "early_light"]), "late": ("braking", ["late"]), "soft": ("braking", ["soft"]), "hard": ("braking", ["hard"]),
           "tight": ("path", ["tight"]), "wide": ("path", ["wide"]), "wide_out": ("path", ["wide_out", "no_room"]),
           "less_in": ("unused", ["trail"]), "less_out": ("unused", ["way_out"]), "held_on": ("unused", ["held_on"]), "late_go": ("unused", ["waited"]),
           "pedal_in": ("overused", ["pedal_in"]), "rotated": ("overused", ["rotated"]), "abs": ("overused", ["abs"]), "pedal_out": ("overused", ["pedal_out"]), "slid_power": ("overused", ["slid_power"])}


def shows(c: dict, action: str) -> np.ndarray | None:
    """Which runs of one corner did this. None when the corner can't show it."""
    have = [c["off"][k] for k in ACTIONS[action][1] if k in c["off"]]
    return np.any(have, axis=0) if have else None


def lost(corners: list[dict], kind: str) -> dict:
    """What missing one part of the Ethos costs: each_s = slower than the runs that matched, in the same corner; per_10 = that
    over all your runs, per 10 corners. It shrinks when you miss less often and when a miss costs less."""
    total = n = missed = priced = 0
    for c in corners:
        if kind not in c["got"]:
            continue
        miss, t = c["got"][kind][0], np.array([r["t"] for r in c["runs"]])
        n, missed = n + len(t), missed + int(miss.sum())
        if miss.any() and not miss.all():
            total += float((t[miss] - t[~miss].mean()).sum())
            priced += int(miss.sum())
    return {"runs": missed, "of": n, "each_s": total / priced if priced else None, "per_10": 10 * total / n if n >= MIN_RUNS else None}


RARE = 0.05            # a strength: you make this mistake in at most this share of your runs
WORTH_S = 0.02         # and it costs you at least this much when you do


def strengths(corners: list[dict]) -> list[dict]:
    """What you almost always get right. First what clearly costs time when you don't (costly), dearest first, then the rest
    (Albert, Dec 28: matters to time, then consistency, ideally both). Not more often than between any two of your runs, or it is no strength."""
    out = []
    for a in ACTIONS:
        n = did = normal = 0
        price, size = [], []
        for c in corners:
            if (m := shows(c, a)) is None:
                continue
            t = np.array([r["t"] for r in c["runs"]])
            n, did, normal = n + len(m), did + int(m.sum()), normal + c["normal"][a] * len(m)
            if m.any() and not m.all():
                price.append(float(t[m].mean() - t[~m].mean()))
                size.append(int(m.sum()))
        if n < 200 or did > RARE * n or did > 1.25 * normal:
            continue
        if len(price) < GRADE_CORNERS:                 # too rare to know what it costs
            out.append({"action": a, "right_pct": 100 * (1 - did / n), "each_s": None, "costly": False, "runs": did, "of": n})
            continue
        w = np.array(size) / sum(size)
        each = float(w @ price)
        costly = each >= WORTH_S and each > 2 * float(np.sqrt((w ** 2 * (np.array(price) - each) ** 2).sum()))
        out.append({"action": a, "right_pct": 100 * (1 - did / n), "each_s": each, "costly": costly, "runs": did, "of": n})
    return sorted(out, key=lambda x: (not x["costly"], -x["each_s"] if x["costly"] else -x["right_pct"]))


def behind(corners: list[dict]) -> dict:
    """For each part of the Ethos: what you did on the runs that missed it. For the four things you do, the most common part of
    the miss. Entry and exit speed are results, so there it is what showed up clearly more often than on the runs that matched."""
    out = {}
    for kind in ("braking", "path", "unused", "overused", "entry", "exit"):
        here, found = [c for c in corners if kind in c["got"]], {}
        for a, (part, _) in ACTIONS.items():
            if kind in ("entry", "exit") or part == kind:
                both = [(c["got"][kind][0], did) for c in here if (did := shows(c, a)) is not None]
                if both and (cmp := compare(np.concatenate([d[m] for m, d in both]), np.concatenate([d[~m] for m, d in both]))):
                    found[a] = cmp
        if kind in ("entry", "exit"):
            found = {a: f for a, f in found.items() if f["clear"]}
        best = max(found, key=lambda a: found[a]["pct"] - found[a]["other_pct"], default=None)
        out[kind] = {**lost(here, kind), "action": best, **({"pct": found[best]["pct"], "other_pct": found[best]["other_pct"], "seen": [found[best][k] for k in ("did", "runs", "others_did", "others")]} if best else {})}
    return out


def example(corners: list[dict], action: str, taught: set[str]) -> dict | None:
    """One clear run of yours that shows a miss, next to your fastest run of that corner: the one that lost the most
    without being a big loss. Never a run from a label sheet: it would give away an answer before a blind relabel."""
    found = []
    for c in corners:
        did = shows(c, action)
        for run, hit in zip(c["runs"], did if did is not None else []):
            gone, best = run["t"] - c["best"]["t"], c["best"]
            if not hit or not 0.03 <= gone <= BIG_S or f"{c['session']}_lap{run['lap']}|{c['name']}" in taught:
                continue
            diff = {k: run[k] - best[k] for k in ("brake_on_m", "peak_brake", "arc_m", "min_kmh", "turn_in_kmh", "exit_kmh", "slow_in_m", "exit_in_m", "throttle_on_m", "brake_off_m", "grip_trail_pct", "grip_out_pct", "slide_in_m", "slide_power_m", "abs_m")
                    if run.get(k) is not None and best.get(k) is not None}
            found.append((gone, {**diff, "lost_s": gone, "session": c["session"], "group": comparable_group(c["session"]), "corner": c["name"], "lap": run["lap"],
                                 "best_lap": best["lap"], "arc": run["arc_m"], "best_arc": best["arc_m"]}))
    return max(found, key=lambda e: e[0])[1] if found else None


def costs(corners: list[dict]) -> dict:
    """What missing each part of the Ethos costs, in seconds per 10 corners. corners: from against_optimum()."""
    return {k + "_s": lost(corners, k)["per_10"] for k in ("braking", "path", "unused", "overused", "entry", "exit")}


def window_of(session: str, by: str) -> str:
    """The week (its Monday) or month (its first day) a session was driven in, or the session itself."""
    day = datetime.strptime(driven_at(session)[:10], "%Y-%m-%d").date()
    return {"week": day - timedelta(days=day.weekday()), "month": day.replace(day=1)}[by].isoformat() if by != "session" else session


def change(windows: list[list[float]], up: bool) -> dict | None:
    """The newest window against the one before it. Each window holds one value per session. "Clear" only when the
    change beats what sessions inside one window normally differ by; None with nothing before it."""
    if len(windows) < 2:
        return None
    old, new = np.array(windows[-2]), np.array(windows[-1])
    diff = float(new.mean() - old.mean())
    left = sum(len(w) for w in windows) - len(windows)                     # sessions that show the normal variation
    if left < MIN_REPEATS:
        return {"diff": diff, "better": (diff > 0) == up, "clear": None, "need": MIN_REPEATS - left}
    sd = np.sqrt(sum(((np.array(w) - np.mean(w)) ** 2).sum() for w in windows) / left)
    noise = MOVED * float(sd * np.sqrt(1 / len(old) + 1 / len(new)))
    return {"diff": diff, "better": (diff > 0) == up, "clear": bool(abs(diff) > noise), "noise": noise}


def progress(points: list[dict], laps: dict[str, list[dict]], by: str) -> dict:
    """Your numbers per week, month or session, oldest first, and lap times on tracks you came back to.
    By session, the newest few are compared with all the ones before: one session alone says little."""
    keys = sorted({window_of(p["session"], by) for p in points}, key=lambda k: driven_at(k) if by == "session" else k)
    inside = {k: [p for p in points if window_of(p["session"], by) == k] for k in keys}
    numbers_of = {}
    for name, up in FOLLOWED.items():
        w = [[p[name] for p in inside[k] if p[name] is not None] for k in keys]
        flat = [v[0] for v in w if v]
        cmp = change([x for x in w if x], up) if by != "session" else \
            change([flat[:-RECENT], flat[-RECENT:]], up) if len(flat) > RECENT + 1 else None
        numbers_of[name] = {"values": [float(np.mean(v)) if v else None for v in w], "change": cmp}
    rows = []
    for g, ps in laps.items():                            # the newest window on this track and car, against your best before it
        last = window_of(ps[-1]["session"], by)
        now, before = [p["best_lap_s"] for p in ps if window_of(p["session"], by) == last], [p["best_lap_s"] for p in ps if window_of(p["session"], by) != last]
        if before:
            rows.append({"group": g, "window": last, "at": driven_at(ps[-1]["session"]), "now_s": min(now), "before_s": min(before)})
    return {"windows": [{"key": k, "sessions": len(inside[k])} for k in keys], "numbers": numbers_of,
            "laps": sorted(rows, key=lambda x: x["at"], reverse=True)}


def against_outside(sessions: dict, group: str, ref, corners: list[dict], name: str) -> dict:
    """Your slowest point and brake point against one outside lap, over all your sessions there. Your own best can't
    show a habit that is in every one of your runs; another driver can."""
    rows = []
    for c in corners:
        rf = corner_features(ls.segment(ref, c["start_m"], c["end_m"]))
        runs = []
        for s, rec in sessions.items():
            hit = next((x for x in rec["corners"] if abs(x["start_m"] - c["start_m"]) <= ls.SAME_CORNER_M
                        and abs(x["end_m"] - c["end_m"]) <= ls.SAME_CORNER_M), None) if comparable_group(s) == group else None
            if hit:                                       # brake points as places on the track: corner starts move a little
                runs += [{**r, "brake_at": None if r["brake_on_m"] is None else hit["start_m"] + r["brake_on_m"]}
                         for r in hit["runs"] if not r["incident"]]
        if len(runs) < MIN_RUNS:
            continue
        runs.sort(key=lambda r: r["t"])
        fast = runs[:max(3, len(runs) // 5)]
        med = lambda rs, k: (lambda v: float(np.median(v)) if len(v) >= len(rs) / 2 else None)([r[k] for r in rs if r[k] is not None])
        both = med(runs, "brake_at") is not None and not np.isnan(rf["brake_on_m"])
        rows.append({"corner": c["name"], "usual_kmh": med(runs, "min_kmh") - rf["min_kmh"], "fast_kmh": med(fast, "min_kmh") - rf["min_kmh"],
                     "brake_m": med(runs, "brake_at") - (c["start_m"] + rf["brake_on_m"]) if both else None, "runs": len(runs)})
    return {"name": name, "group": group, "rows": rows}


# the strengths and weaknesses followed over time: number -> higher is better
FOLLOWED = {"pace_pct": True, "brake_m": False, "one_go_pct": True, "clean_pct": True,
            "small_s": False, "braking_s": False, "path_s": False, "unused_s": False, "overused_s": False, "entry_s": False, "exit_s": False}


def numbers(stats: list[dict]) -> dict:
    """The driver's numbers over any set of corners: one session, one car, or everything."""
    total = lambda k: float(sum(x[k] for x in stats))
    mean = lambda k: float(np.mean(v)) if (v := [x[k] for x in stats if x[k] is not None]) else None
    phases = np.maximum(np.sum([x["phases"] for x in stats], axis=0), 0)
    return {"pace_pct": 100 * total("best") / total("usual"), "clean_pct": 100 * (1 - total("big") / total("n")),
            "brake_m": mean("brake_m"), "brake_pct": 100 * (mean("brake_pct") or 0),
            "one_go_pct": 100 * (1 - total("lifted") / total("ok")),
            "mistakes_pct": 100 * total("lost_big") / total("lost_all") if total("lost_all") else 0,
            "small_s": (total("lost_all") - total("lost_big")) / max(total("n") - total("big"), 1),
            "big_s": total("lost_big") / total("big") if total("big") else None, "big_every": total("n") / total("big") if total("big") else None,
            "phases": [float(x) for x in 100 * phases / phases.sum()] if phases.sum() else None}


def summary(sessions: dict, taught: set[str] = frozenset()) -> dict:
    """Everything the tab shows that comes from your laps."""
    order = sorted(sessions, key=driven_at)
    points, every, stats, cars, cold = [], [], [], {}, []
    seen = {s: against_optimum(sessions[s]["corners"], 0, s) for s in order}            # every counted run against your fastest there
    whole = [c for s in order for c in seen[s]]
    for s in order:
        got = [x for x in map(corner_stats, sessions[s]["corners"]) if x]
        if not got:
            continue
        every += sessions[s]["corners"]
        stats += got
        cars.setdefault(car_of(s), []).append((s, got))
        points.append({"session": s, "car": car_of(s), "lap_s": sum(x["usual"] - x["best"] for x in got), **numbers(got), **costs(seen[s])})
        if (c := cold_start(got)) is not None:
            cold.append(c)
    again: dict[str, list] = {}                          # the same track, car and season, driven more than once
    for s in order:
        if sessions[s]["best_lap_s"]:
            again.setdefault(comparable_group(s), []).append({"session": s, "best_lap_s": sessions[s]["best_lap_s"]})
    v = np.array(cold)
    return {
        "points": points, "you": {**numbers(stats), **costs(whole)} if stats else None, "habits": habits(every), "behind": behind(whole), "strong": strengths(whole), "examples": {a: e for a in ACTIONS if (e := example(whole, a, taught))}, "low": low_min_speed(every), "ethos": ethos_views(sessions),
        "facts": {"laps": sum(x["laps"] for x in sessions.values()), "km": sum(x["laps"] * x["length_m"] for x in sessions.values()) / 1000,
                  "sessions": len(sessions), "corners": sum(len(c["runs"]) for x in sessions.values() for c in x["corners"]),
                  "tracks": len({group_of(s).split("_")[0] for s in sessions}), "since": min(map(driven_at, sessions), default="")},
        "cold": {"s": float(v.mean()), "sessions": len(v), "slower": int((v > 0).sum()),
                 "clear": bool(v.mean() > SURE * v.std(ddof=1) / np.sqrt(len(v)))} if len(v) >= 4 else None,
        "progress": {by: progress(points, again, by) for by in ("week", "month", "session")},
        "cars": sorted(({"car": c, "sessions": len(ss), "laps": sum(sessions[s]["laps"] for s, _ in ss), **numbers([x for _, got in ss for x in got]),
                         **costs([c for s, _ in ss for c in seen[s]])} for c, ss in cars.items()), key=lambda e: -e["laps"]),
    }


def days(sessions: dict) -> list[dict]:
    """Every day you drove, oldest first, with the laps counted that day."""
    out: dict[str, int] = {}
    for s, x in sessions.items():
        out[driven_at(s)[:10]] = out.get(driven_at(s)[:10], 0) + x["laps"]
    return [{"day": d, "laps": out[d]} for d in sorted(out)]


def snapshot(sessions: dict, first: str = "", last: str = "") -> dict:
    """The sessions driven from one day to another ('2026-12-01'), both included; '' = no limit. A snapshot is made again
    from your history, so old and new follow the same rules."""
    for d in (first, last):
        if d and not re.fullmatch(r"\d{4}-\d{2}-\d{2}", d):
            raise ValueError("Unknown date.")
    return {s: x for s, x in sessions.items() if (not first or driven_at(s)[:10] >= first) and (not last or driven_at(s)[:10] <= last)}


def build(root: Path, groups: list[dict], corners_of, outside, labels: list[tuple[str, str]], taught: set[str] = frozenset(), first: str = "", last: str = "") -> dict:
    """first, last: the days of the snapshot(), everything by default. groups: every track and car with its sessions. corners_of(session, group) -> (corners, lap length).
    outside(group) -> [(lap on the 1 m grid, corners, name)]. labels: your first-pass (cause, direction), each run once. taught: runs in label
    sheets, never shown as an example."""
    store, skipped, dirty = load_store(root), [], False
    for g in groups:
        for s in g["sessions"]:
            if re.match(r"session_", s):                  # recorded before sessions were named after track and car
                continue
            if not driven_at(s):
                skipped.append({"session": s, "why": "the folder name must be <track>_<car>_<YYYY-MM-DD_HHMM>"})
                continue
            sig = [[n, t] for n, t in ls.signature(root / "laps" / s)]
            try:
                corners, length = corners_of(s, g)
                key = [MEASURED, sig, [[c["name"], c["start_m"], c["end_m"]] for c in corners]]
                if store.get(s, {}).get("key") != key:
                    store[s] = {**measure(root / "laps" / s, corners, length), "key": key}
                    dirty = True
            except Exception as e:  # noqa: BLE001   one broken session shouldn't hide the profile
                skipped.append({"session": s, "why": str(e)})
    if dirty:
        save_store(root, store)
    every, store = store, snapshot(store, first, last)
    out = summary(store, taught)
    out["days"], out["snap"] = days(every), {"sessions": sorted(store)}
    if first:                                             # change over time needs what came before the snapshot too
        out["progress"] = summary(snapshot(every, "", last))["progress"]
    if first or last:                                     # labels carry no driving date to cut them by
        labels = []
    out["skipped"], out["updated"] = skipped, datetime.now().isoformat(timespec="minutes")
    out["outside"] = []
    for g in groups:
        for ref, corners, name in outside(g):
            o = against_outside(store, g["group"], ref, corners, name)
            if o["rows"]:
                out["outside"].append(o)
    roots: dict[str, int] = {}
    for cause, direction in labels:
        roots[root_of(cause, direction)] = roots.get(root_of(cause, direction), 0) + 1
    out["labels"] = {"n": len(labels), "roots": dict(sorted(roots.items(), key=lambda kv: (kv[0] == "Other", -kv[1])))}
    return out
