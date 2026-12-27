"""Case study: your fastest laps and corners against an outside lap (a pro's lap read from video,
or a Garage 61 export). Used by the labeling screen's "Case study" tab. Nothing here is labeled
or counted: it's for learning, so it never touches the sheets.

Outside laps live in raw\\pro_laps\\<track>_<car>_<anything>\\*.csv, with an optional
<lap>.source.json (name, and for video laps the measured errors, see lap_tools.lap_source).
The page's "Add a Garage 61 lap" button turns a Garage 61 CSV export into one of those.
"""

from __future__ import annotations

import io
import json
import re
from pathlib import Path

import numpy as np
import pandas as pd

from lap_tools import (ALL_COLS, corner_features, excluded_laps, lap_offtrack_kind, lap_source, lap_time, line_features,
                       load_context, load_lap, offtrack_policy, resample_by_distance, reset_jumps, segment_time,
                       too_fast)

SESSION_NAME = re.compile(r"^(.+?)_(\d{4}-\d{2}-\d{2})(?:_(\d{4}))?$")     # <track>_<car>_<date>_<HHMM>
G = 9.80665
MPS_MAX = 130.0            # a "Speed" column that goes above this can't be m/s, so it's km/h
OFF_TRACK_MAX_M = 40.0     # an outside lap whose GPS is typically further than this from yours is another track
EVEN_WITHIN = 0.15         # samples count as evenly timed if 90% of the steps are this close to the usual one
POSITION_TYPES = {1: 2, 2: 1, 3: 3, 4: 0}      # Garage 61's pit lane, pit stop, on track, off track -> iRacing's numbers
TIME_FIX_MAX = 0.02        # trust the lap time in the file name if it's within 2% of the rebuilt one


def group_of(folder: str) -> str:
    """'<track>_<car>' of a session folder: sessions and outside laps with the same one compare."""
    m = SESSION_NAME.match(folder)
    return m.group(1) if m else folder


def driven_at(folder: str) -> str:
    """When a session was driven, from its name ('2026-12-22_1245'); sorts as text, '' if unknown."""
    m = SESSION_NAME.match(folder)
    return f"{m.group(2)}_{m.group(3) or '0000'}" if m else ""


def reference_laps(root: Path, group: str) -> list[dict]:
    """Outside laps for one track and car. Stitched ones ("best corners") are not one real lap."""
    out = []
    for p in sorted((root / "raw" / "pro_laps").glob("*/*.csv")):
        if p.parent.name != group and not p.parent.name.startswith(group + "_"):
            continue
        s = lap_source(p)
        out.append({"id": p.relative_to(root).as_posix(), "name": s.get("name") or p.stem.replace("_", " "),
                    "source": s.get("source", "telemetry"), "stitched": "best corners" in s.get("name", "").lower()})
    return out


def normal_laps(folder: Path, length_m: float) -> dict[str, float]:
    """{lap: time} of the laps that may count as your fastest: no warm-up, staged, reset or incident
    laps (the same rules as make_label_sheets.py)."""
    skip, ctx, policy = excluded_laps(folder), load_context(folder), offtrack_policy()
    times = {}
    for p in sorted(folder.glob("*_lap*.csv")):
        c = ctx.get(p.stem, {})
        if p.stem in skip or c.get("reset") or (c.get("incidents_added") or 0) > 0 or lap_offtrack_kind(c, policy) == "mistake":
            continue
        try:
            lap = load_lap(p)
            if not reset_jumps(lap):
                times[p.stem] = full_lap_time(lap, length_m)
        except Exception:  # noqa: BLE001   one unreadable lap shouldn't hide the rest
            continue
    fast = too_fast(times)
    return {k: t for k, t in times.items() if k not in fast}


def track_info(folder: Path) -> tuple[float | None, list[float]]:
    """iRacing's lap length (m) and where each sector starts (m), from the session's sectors.json."""
    p = folder / "sectors.json"
    s = json.loads(p.read_text()) if p.exists() else {}
    length = s.get("track_length_m")
    return length, [x * length for x in s.get("start_pct") or []] if length else []


def to_the_line(lap: pd.DataFrame, length_m: float) -> tuple[float, float]:
    """Seconds from the line to a lap's first sample, and from its last sample to the line. With them,
    our lap times match iRacing's own within 0.002 s (checked on 16 laps)."""
    v = np.maximum(lap["speed"].iloc[[0, -1]].values / 3.6, 1.0)
    return float(max(lap["dist"].iloc[0], 0) / v[0]), float(max(length_m - lap["dist"].iloc[-1], 0) / v[1])


def full_lap_time(lap: pd.DataFrame, length_m: float) -> float:
    """The lap time as iRacing shows it, from line to line."""
    return lap_time(lap) + sum(to_the_line(lap, length_m))


def sector_times(lap: pd.DataFrame, starts_m: list[float], length_m: float) -> list[float]:
    """iRacing's sector times. Empty if the session has no sectors."""
    if len(starts_m) < 2:
        return []
    head, _ = to_the_line(lap, length_m)
    at = np.interp(starts_m[1:], lap["dist"], lap["t"]) - lap["t"].iloc[0] + head
    return np.diff([0.0, *at, full_lap_time(lap, length_m)]).tolist()


def line_row(run_seg: pd.DataFrame, ref_seg: pd.DataFrame) -> dict:
    """The d_line_* columns a label sheet row carries, for one comparison."""
    f = line_features(run_seg, ref_seg, corner_features(ref_seg)["apex_m"])
    return {f"d_{k}": v for k, v in f.items()}


# ---------------------------------------------------------------- Garage 61 export -> standard lap

def read_name(filename: str) -> dict:
    """'Garage 61 - <driver> - <car> - <track> - 02.01.345 - <id>.csv' -> its parts (missing ones left out)."""
    stem = Path(filename).stem
    out: dict = {}
    m = re.search(r"(?<!\d)(\d{1,2})\.(\d{2})\.(\d{3})(?!\d)", stem)
    if m:
        out["time_s"] = int(m[1]) * 60 + int(m[2]) + int(m[3]) / 1000
        out["time"] = f"{int(m[1])}:{m[2]}.{m[3]}"
    parts = [x.strip() for x in stem.split(" - ")]
    if len(parts) >= 4 and parts[0].lower().startswith("garage"):
        out["driver"], out["car"], out["track"] = parts[1], parts[2], parts[3]
    return out


def garage61_lap(text: str, length_m: float, time_s: float | None = None) -> pd.DataFrame:
    """A Garage 61 CSV export in the standard columns. The export has the lap position as a share of the
    lap and no clock. Meters come from your own lap's length. Its samples are evenly spaced in time, so the
    row number is the clock, set by the lap time in the file name. A file with uneven samples (edited, or
    another export version) falls back to distance / speed, which is up to about 0.1 s off in a corner."""
    raw = pd.read_csv(io.StringIO(text.lstrip("\ufeff")))
    raw.columns = [str(c).strip() for c in raw.columns]
    need = ["Speed", "LapDistPct", "Brake", "Throttle", "SteeringWheelAngle", "Gear", "LatAccel"]
    missing = [c for c in need if c not in raw]
    if missing:
        raise ValueError(f"This doesn't look like a Garage 61 lap export: no {', '.join(missing)} column.")
    pct = raw["LapDistPct"].astype(float).values
    wraps = np.flatnonzero(np.diff(pct) < -0.5)              # a few samples from the lap before or after
    if len(wraps):
        edges = [0, *(wraps + 1), len(raw)]
        a, b = max(zip(edges, edges[1:]), key=lambda e: e[1] - e[0])
        raw = raw.iloc[a:b].reset_index(drop=True)
        pct = raw["LapDistPct"].astype(float).values
    if len(raw) < 100 or pct.min() > 0.02 or pct.max() < 0.98:
        raise ValueError("This export doesn't cover a whole lap.")
    raw["row"] = np.arange(len(raw), dtype=float)
    raw = raw[pct > np.maximum.accumulate(np.concatenate([[-1.0], pct[:-1]]))].reset_index(drop=True)   # forward only
    num = lambda c: pd.to_numeric(raw[c], errors="coerce").astype(float)
    speed = num("Speed")
    speed = speed if speed.max() > MPS_MAX else speed * 3.6
    v = np.maximum(speed.values / 3.6, 1.0)
    dist = num("LapDistPct").values * length_m
    step = np.diff(dist) / ((v[1:] + v[:-1]) / 2)
    rows = raw["row"].values
    per_row = step / np.diff(rows)
    even = np.mean(np.abs(per_row / np.median(per_row) - 1) < EVEN_WITHIN) > 0.9
    head, tail = dist[0] / v[0], max(length_m - dist[-1], 0) / v[-1]                     # line to first sample, last to line
    run = (rows - rows[0]) * float(np.median(per_row)) if even else np.concatenate([[0.0], np.cumsum(step)])
    whole = head + run[-1] + tail
    if time_s and abs(whole / time_s - 1) <= TIME_FIX_MAX:
        run = run * (time_s - head - tail) / run[-1]
    t = head + run                                                                       # 0 at the line
    lap = pd.DataFrame({"t": t, "dist": dist, "speed": speed, "brake": num("Brake"), "throttle": num("Throttle"),
                        "gear": num("Gear"), "steer": np.degrees(num("SteeringWheelAngle")), "lat_g": num("LatAccel") / G})
    lap["long_g"] = num("LongAccel") / G if "LongAccel" in raw else np.gradient(v, t) / G
    lap["yaw_rate"] = np.degrees(num("YawRate")) if "YawRate" in raw else np.degrees(num("LatAccel") / v)
    for col, src in (("rpm", "RPM"), ("lat", "Lat"), ("lon", "Lon")):
        if src in raw:
            lap[col] = num(src)
    if "PositionType" in raw:
        lap["surface"] = num("PositionType").map(POSITION_TYPES)
    if "ABSActive" in raw:
        lap["abs"] = (raw["ABSActive"].astype(str).str.strip().str.lower().isin(["true", "1", "1.0"])).astype(float)
    lap = lap.reindex(columns=ALL_COLS)
    ends = lap.iloc[[0, -1]].copy()                          # sparse exports stop short of the line: reach it
    ends["dist"], ends["t"] = [0.0, length_m], [0.0, t[-1] + tail]
    lap = pd.concat([ends.iloc[:1] if dist[0] > 0 else None, lap, ends.iloc[1:] if dist[-1] < length_m else None], ignore_index=True)
    return lap


def gps_gap_m(lap: pd.DataFrame, mine: pd.DataFrame) -> float | None:
    """How far a lap typically runs from yours (m), whatever the timing; None without GPS."""
    a, b = lap[["lat", "lon"]].dropna().values[::20], mine[["lat", "lon"]].dropna().values[::5]
    if not len(a) or not len(b):
        return None
    k = np.array([110_540, 111_320 * np.cos(np.radians(b[:, 0].mean()))])
    a, b = a * k, b * k
    return float(np.median([np.hypot(*(b - p).T).min() for p in a]))


def add_garage61(root: Path, group: str, filename: str, text: str, mine: pd.DataFrame) -> dict:
    """Save one Garage 61 export as an outside lap for this track and car. `mine` = one of your laps there."""
    info = read_name(filename)
    lap = garage61_lap(text, float(mine["dist"].max()), info.get("time_s"))
    gap = gps_gap_m(lap, mine)
    if gap is not None and gap > OFF_TRACK_MAX_M:
        raise ValueError("This lap is from another track: its GPS doesn't follow yours.")
    secs = info.get("time_s") or lap_time(lap)
    shown = info.get("time") or f"{int(secs // 60)}:{secs % 60:06.3f}"
    name = f"{info.get('driver') or Path(filename).stem} ({shown}), Garage 61"
    slug = re.sub(r"[^a-z0-9]+", "-", Path(filename).stem.lower()).strip("-")[:90] or "lap"
    out = root / "raw" / "pro_laps" / f"{group}_garage61"
    every_m = round(float(np.median(np.diff(lap["dist"]))), 1)       # brake and throttle points can't be finer than this
    out.mkdir(parents=True, exist_ok=True)
    lap.to_csv(out / f"{slug}.csv", index=False)
    (out / f"{slug}.source.json").write_text(json.dumps(
        {"source": "telemetry", "name": name, "from": "Garage 61", "car": info.get("car", ""), "file": filename, "every_m": every_m}, indent=1),
        encoding="utf-8")
    car = f" Car in the file: {info['car']}." if info.get("car") else ""
    return {"id": (out / f"{slug}.csv").relative_to(root).as_posix(), "msg": f"Added {name}.{car}"}


# ---------------------------------------------------------------- the comparison

# What to say about a corner in one line: inputs first, in driving order, then what came of them.
SAY = ["brake_on_m", "peak_brake", "brake_release_m", "min_kmh", "throttle_on_m", "full_throttle_m", "coast_m", "gear_apex"]


def corner_list(corners: dict) -> list[tuple[dict, dict]]:
    return [(cx, c) for cx in corners["complexes"] for c in cx["corners"]]


def load_reference(root: Path, rel: str, length_m: float) -> tuple[pd.DataFrame, dict, float]:
    """An outside lap on the 1 m grid, where it came from, and its lap time to the line (length_m, from your lap)."""
    p = root / rel
    lap = load_lap(p)
    return resample_by_distance(lap), lap_source(p), full_lap_time(lap, length_m)


def corner_time(lap: pd.DataFrame, c: dict) -> float:
    return segment_time(lap, c["start_m"], c["end_m"])

