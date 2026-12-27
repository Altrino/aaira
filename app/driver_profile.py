"""Your driver profile: the habits that show up in every track and car, and whether they are shrinking. Used by the
labeling screen's "Profile" tab.

Built from the laps alone, by plain code: no AI, and no labels in any score. Labels only appear as "what you name most".

Three numbers are tracked, one point per session:
  room_s     how far your usual run is from your best, per corner. "Best" = the best you'd expect in 8 runs, so a
             long session doesn't look worse just because it had more chances at one great run.
  give_kmh   how much lower your min speed is in your usual runs than in your fastest third.

A low min speed is a result, not a cause (Albert, Dec 26). So your lowest min speed runs are split by what the car did
at the slowest point: overslowed (about the usual arc, less grip used) or a tighter arc (which needs a lower speed).
  big_pct    corner runs that lost more than 0.3 s to your usual, or had an incident.

Each session is measured once and kept in pilot\\driver_profile.json, so the history survives deleted laps.
"""
from __future__ import annotations

import json
import re
from datetime import datetime
from math import comb
from pathlib import Path

import numpy as np

import line_study as ls
from case_study import driven_at, full_lap_time, group_of
from lap_tools import corner_features

VERSION = 2            # raise it when a measurement changes: every session is then measured again
STORE = "driver_profile.json"
MIN_RUNS = 8           # runs a corner needs in one session before it counts
BIG_S = 0.3            # over your usual by this much = a big loss (same as the label sheets' "easy win")
CAP_S = 1.0            # one spin counts as this much at most, or it would drown everything else
EDGE = 0.2             # "a lot more / less than usual" = the outer fifth of your runs on each side
NEAR = 12              # samples (about 1 m each) either side of the slowest point for the arc and the grip there
MOSTLY = 2 / 3         # a drop in min speed is put down to one reason when that explains at least this share of it
MIN_CORNERS = 8        # corners needed before an input is judged
SURE = 2.5             # a cost counts as clear when it is this many standard errors above zero
MIN_SESSIONS = 6       # sessions needed before "getting better" can be said at all
MOVED = 3              # standard errors a change must beat: about 2 in 100 by luck, since the page is looked at often
RECENT = 3             # ... comparing this many newest sessions with the ones before

# input -> (name, "a lot less" in words, "a lot more" in words)
INPUTS = {
    "min_kmh": ("Min speed", "Lower", "Higher"),
    "brake_on_m": ("Brake point", "Too early", "Too late"),
    "peak_brake": ("Brake pressure", "Too light", "Too hard"),
    "brake_off_m": ("End of brake release", "Too early", "Too late"),
    "throttle_on_m": ("Throttle pickup", "Too early", "Too late"),
}
KEEP = [*INPUTS, "exit_kmh"]
ARC = ("arc_m", "grip_g")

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


# ---------------------------------------------------------------- one session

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
    for c in corners:
        runs = []
        for r in ls.runs_through(stretches, c)[0]:
            f = corner_features(r["seg"])
            runs.append({"lap": r["lap"].rsplit("_lap", 1)[-1], "t": round(r["time_s"], 4), "incident": r["kind"] == "incident",
                         **{k: None if f[k] is None or np.isnan(f[k]) else round(float(f[k]), 3) for k in KEEP}, **at_slowest(r["seg"])})
        out.append({"name": c["name"], "start_m": c["start_m"], "end_m": c["end_m"], "runs": runs})
    whole = [full_lap_time(s["grid"], length_m) for s in stretches
             if s["parts"] == 1 and not s["bad"] and s["grid"]["dist"].iloc[0] < 50 and s["grid"]["dist"].iloc[-1] > length_m - 50]
    return {"corners": out, "laps": len({s["lap"] for s in stretches}), "best_lap_s": round(min(whole), 3) if whole else None}


def load_store(root: Path) -> dict:
    try:
        s = json.loads((root / "pilot" / STORE).read_text(encoding="utf-8"))
        return s["sessions"] if s.get("version") == VERSION else {}
    except (OSError, ValueError, KeyError):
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


def corner_stats(c: dict) -> dict | None:
    """One corner in one session. None with too few runs."""
    clean = [r for r in c["runs"] if not r["incident"]]
    if len(clean) < MIN_RUNS:
        return None
    usual = float(np.median([r["t"] for r in clean]))
    big = sum(r["incident"] or r["t"] > usual + BIG_S for r in c["runs"])
    ok = sorted((r for r in clean if r["t"] <= usual + BIG_S), key=lambda r: r["t"])
    if len(ok) < MIN_RUNS:
        return None
    third = max(3, round(len(ok) / 3))
    t = np.array([r["t"] for r in ok])
    return {"name": c["name"], "n": len(c["runs"]), "big": big, "usual": usual, "room_s": float(np.median(t)) - expected_best(t),
            "give_kmh": float(np.mean([r["min_kmh"] for r in ok[:third]]) - np.median([r["min_kmh"] for r in ok[third:]])),
            "slowest_kmh": float(np.median([r["min_kmh"] for r in ok]))}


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


def low_min_speed(corners: list[dict]) -> dict:
    """Your lowest fifth of min speeds in each corner, by reason."""
    out = {"overslowed": 0, "tighter arc": 0, "both": 0}
    for c in corners:
        runs = [r for r in c["runs"] if not r["incident"] and r["arc_m"]]
        if len(runs) < MIN_RUNS:
            continue
        cut = np.quantile([r["min_kmh"] for r in runs], EDGE)
        arc, grip = (float(np.median([r[k] for r in runs])) for k in ARC)
        for r in runs:
            if r["min_kmh"] <= cut and (why := split_drop(r, arc, grip)):
                out[why] += 1
    return out


def change(values: list[float]) -> dict:
    """Is this number moving? values: one per session, oldest first. Lower is better. Says so only when the newest
    sessions differ from the older ones by more than sessions normally differ."""
    v = np.array(values, dtype=float)
    if len(v) < MIN_SESSIONS:
        return {"say": "early", "need": MIN_SESSIONS - len(v)}
    old, new = v[:-RECENT], v[-RECENT:]
    sd = np.sqrt((((old - old.mean()) ** 2).sum() + ((new - new.mean()) ** 2).sum()) / (len(v) - 2))
    noise = MOVED * float(sd * np.sqrt(1 / len(old) + 1 / len(new)))
    diff = float(new.mean() - old.mean())
    return {"say": "same" if abs(diff) <= noise else "better" if diff < 0 else "worse", "diff": diff, "noise": noise}


def against_outside(sessions: dict, group: str, ref, corners: list[dict], name: str) -> dict:
    """Your slowest point and brake point against one outside lap, over all your sessions there. Your own best can't
    show a habit that is in every one of your runs; another driver can."""
    rows = []
    for c in corners:
        rf = corner_features(ls.segment(ref, c["start_m"], c["end_m"]))
        runs = []
        for s, rec in sessions.items():
            hit = next((x for x in rec["corners"] if abs(x["start_m"] - c["start_m"]) <= ls.SAME_CORNER_M
                        and abs(x["end_m"] - c["end_m"]) <= ls.SAME_CORNER_M), None) if group_of(s) == group else None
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


def summary(sessions: dict) -> dict:
    """Everything the tab shows that comes from your laps."""
    order = sorted(sessions, key=driven_at)
    points, spots, every = [], {}, []
    for s in order:
        got = [x for x in map(corner_stats, sessions[s]["corners"]) if x]
        if not got:
            continue
        every += sessions[s]["corners"]
        n = sum(x["n"] for x in got)
        points.append({"session": s, "car": car_of(s), "laps": sessions[s]["laps"], "corners": len(got), "runs": n,
                       "best_lap_s": sessions[s]["best_lap_s"], "room_s": float(np.mean([x["room_s"] for x in got])),
                       "lap_room_s": float(sum(x["room_s"] for x in got)), "give_kmh": float(np.mean([x["give_kmh"] for x in got])),
                       "big_pct": 100 * sum(x["big"] for x in got) / n})
        spots[group_of(s)] = (s, got)                     # the newest session of each track and car
    cars = {}
    for p in points:
        cars.setdefault(p["car"], []).append(p)
    mean = lambda ps, k: float(np.mean([p[k] for p in ps]))
    stats = [x for s in order for x in map(corner_stats, sessions[s]["corners"]) if x]
    again = {}
    for p in points:
        again.setdefault(group_of(p["session"]), []).append(p)
    latest = points[-1]["session"] if points else ""
    worst = sorted(spots[group_of(latest)][1], key=lambda x: -x["room_s"])[:3] if points else []
    return {
        "points": points, "tracks": len({group_of(p["session"]).split("_")[0] for p in points}), "habits": habits(every), "low": low_min_speed(every),
        "give": {"agree": sum(x["give_kmh"] > 0 for x in stats), "corners": len(stats)},
        "trend": {k: change([p[k] for p in points]) for k in ("room_s", "give_kmh", "big_pct")},
        "cars": [{"car": c, "sessions": len(ps), **{k: mean(ps, k) for k in ("room_s", "give_kmh", "big_pct")}} for c, ps in cars.items()],
        "again": [{"group": g, "points": ps} for g, ps in again.items() if len(ps) > 1],
        "next": {"session": latest, "group": group_of(latest), "corners": worst},
    }


def build(root: Path, groups: list[dict], corners_of, outside, labels: list[tuple[str, str]]) -> dict:
    """groups: every track and car with its sessions. corners_of(session, group) -> (corners, lap length).
    outside(group) -> [(lap on the 1 m grid, corners, name)]. labels: your first-pass (cause, direction), each run once."""
    store, skipped, dirty = load_store(root), [], False
    for g in groups:
        for s in g["sessions"]:
            if re.match(r"session_", s):                  # recorded before sessions were named after track and car
                continue
            sig = [[n, t] for n, t in ls.signature(root / "laps" / s)]
            try:
                corners, length = corners_of(s, g)
                key = [sig, [[c["name"], c["start_m"], c["end_m"]] for c in corners]]
                if store.get(s, {}).get("key") != key:
                    store[s] = {**measure(root / "laps" / s, corners, length), "key": key}
                    dirty = True
            except Exception as e:  # noqa: BLE001   one broken session shouldn't hide the profile
                skipped.append({"session": s, "why": str(e)})
    if dirty:
        save_store(root, store)
    out = summary(store)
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
