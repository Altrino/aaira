"""Your driver profile: who you are as a driver, from every track and car together. Used by the labeling screen's
"Profile" tab, which reads like a funnel: an introduction first, then the numbers, then the details (Albert, Dec 26).
Single corners don't belong here: Case study and My lines do that.

Built from the laps alone, by plain code: no AI, and no labels in any score. Labels only appear as "what you name most".

Four numbers are followed, one point per session:
  pace_pct       your usual corner time as a share of your best: 100 = every run is your best. "Best" = the best you'd
                 expect in 8 runs, so a long session doesn't look worse just because it had more chances at one great run.
  clean_pct      corner runs without a big loss (0.3 s over your usual, or an incident).
  brake_m        how far your brake point usually moves from lap to lap.
  give_kmh       how much lower your min speed is in your usual runs than in your fastest third.

A low min speed is a result, not a cause (Albert, Dec 26). So your lowest min speed runs are split by what the car did
at the slowest point: overslowed (about the usual arc, less grip used) or a tighter arc (which needs a lower speed).

Each session is measured once and kept in pilot\\driver_profile.json, so the history survives deleted laps.
"""
from __future__ import annotations

import json
import re
from datetime import datetime, timedelta
from math import comb
from pathlib import Path

import numpy as np

import line_study as ls
from case_study import driven_at, full_lap_time, group_of
from lap_tools import corner_features, segment_time

VERSION = 3            # raise it when a measurement changes: every session is then measured again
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
    "min_kmh": ("Min speed", "Lower", "Higher"),
    "brake_on_m": ("Brake point", "Too early", "Too late"),
    "peak_brake": ("Brake pressure", "Too light", "Too hard"),
    "brake_off_m": ("End of brake release", "Too early", "Too late"),
    "throttle_on_m": ("Throttle pickup", "Too early", "Too late"),
}
KEEP = [*INPUTS, "throttle_lift"]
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
        runs, found = [], ls.runs_through(stretches, c)[0]
        clean = [r for r in found if r["kind"] != "incident"]
        if not clean:
            continue
        ff = corner_features(min(clean, key=lambda r: r["time_s"])["seg"])     # your fastest run sets where entry, middle and exit are
        mid_m = c["start_m"] + ff["apex_m"]
        exit_m = c["start_m"] + ff["full_throttle_m"] if ff["full_throttle_m"] > ff["apex_m"] else mid_m
        for r in found:
            f = corner_features(r["seg"])
            runs.append({"lap": r["lap"].rsplit("_lap", 1)[-1], "t": round(r["time_s"], 4), "incident": r["kind"] == "incident",
                         "t_in": round(segment_time(r["seg"], c["start_m"], mid_m), 4), "t_mid": round(segment_time(r["seg"], mid_m, exit_m), 4) if exit_m > mid_m + 2 else 0.0,
                         **{k: None if f[k] is None or np.isnan(f[k]) else round(float(f[k]), 3) for k in KEEP}, **at_slowest(r["seg"])})
        out.append({"name": c["name"], "start_m": c["start_m"], "end_m": c["end_m"], "runs": runs})
    whole = [full_lap_time(s["grid"], length_m) for s in stretches
             if s["parts"] == 1 and not s["bad"] and s["grid"]["dist"].iloc[0] < 50 and s["grid"]["dist"].iloc[-1] > length_m - 50]
    return {"corners": out, "laps": len({s["lap"] for s in stretches}), "length_m": length_m, "best_lap_s": round(min(whole), 3) if whole else None}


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
    fast, rest = ok[:third], ok[third:]
    more = lambda f: float(np.mean([f(r) for r in rest]) - np.mean([f(r) for r in fast]))
    lost = lambda r: min(max(r["t"] - best, 0), CAP_S)
    bad = [r for r in c["runs"] if r["incident"] or r["t"] > usual + BIG_S]
    return {"n": len(c["runs"]), "big": len(bad), "usual": usual, "best": best,
            "give_kmh": float(np.mean([r["min_kmh"] for r in fast]) - np.median([r["min_kmh"] for r in rest])),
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


FOLLOWED = {"pace_pct": True, "clean_pct": True, "brake_m": False, "give_kmh": False}      # number -> higher is better


def numbers(stats: list[dict]) -> dict:
    """The driver's numbers over any set of corners: one session, one car, or everything."""
    total = lambda k: float(sum(x[k] for x in stats))
    mean = lambda k: float(np.mean(v)) if (v := [x[k] for x in stats if x[k] is not None]) else None
    phases = np.maximum(np.sum([x["phases"] for x in stats], axis=0), 0)
    return {"pace_pct": 100 * total("best") / total("usual"), "clean_pct": 100 * (1 - total("big") / total("n")),
            "brake_m": mean("brake_m"), "brake_pct": 100 * (mean("brake_pct") or 0), "give_kmh": mean("give_kmh"),
            "one_go_pct": 100 * (1 - total("lifted") / total("ok")),
            "mistakes_pct": 100 * total("lost_big") / total("lost_all") if total("lost_all") else 0,
            "phases": [float(x) for x in 100 * phases / phases.sum()] if phases.sum() else None}


def summary(sessions: dict) -> dict:
    """Everything the tab shows that comes from your laps."""
    order = sorted(sessions, key=driven_at)
    points, every, stats, cars, cold = [], [], [], {}, []
    for s in order:
        got = [x for x in map(corner_stats, sessions[s]["corners"]) if x]
        if not got:
            continue
        every += sessions[s]["corners"]
        stats += got
        cars.setdefault(car_of(s), []).append((s, got))
        points.append({"session": s, "car": car_of(s), **numbers(got)})
        if (c := cold_start(got)) is not None:
            cold.append(c)
    again: dict[str, list] = {}                          # the same track and car, driven more than once
    for s in order:
        if sessions[s]["best_lap_s"]:
            again.setdefault(group_of(s), []).append({"session": s, "best_lap_s": sessions[s]["best_lap_s"]})
    v = np.array(cold)
    return {
        "points": points, "you": numbers(stats) if stats else None, "habits": habits(every), "low": low_min_speed(every),
        "facts": {"laps": sum(x["laps"] for x in sessions.values()), "km": sum(x["laps"] * x["length_m"] for x in sessions.values()) / 1000,
                  "sessions": len(sessions), "corners": sum(len(c["runs"]) for x in sessions.values() for c in x["corners"]),
                  "tracks": len({group_of(s).split("_")[0] for s in sessions}), "since": min(map(driven_at, sessions), default="")},
        "cold": {"s": float(v.mean()), "sessions": len(v), "slower": int((v > 0).sum()),
                 "clear": bool(v.mean() > SURE * v.std(ddof=1) / np.sqrt(len(v)))} if len(v) >= 4 else None,
        "progress": {by: progress(points, again, by) for by in ("week", "month", "session")},
        "cars": sorted(({"car": c, "sessions": len(ss), "laps": sum(sessions[s]["laps"] for s, _ in ss),
                         **numbers([x for _, got in ss for x in got])} for c, ss in cars.items()), key=lambda e: -e["laps"]),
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
