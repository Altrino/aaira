"""Shared helpers for the labeling pilot.

Every lap is stored as one CSV with these standard columns (one row per sample):

    t         seconds since the lap started
    dist      meters since the start/finish line (iRacing LapDist)
    speed     km/h
    brake     0..1 pedal
    throttle  0..1 pedal
    gear      integer
    steer     steering wheel angle, degrees
    lat_g     lateral acceleration, g
    long_g    longitudinal acceleration, g
    yaw_rate  degrees per second
    rpm       engine revs per minute          (optional: blank if the source lacks it)
    lat, lon  GPS position in degrees         (optional: needed for line comparisons)

Slow-changing conditions (fuel, tire wear and temps, track and air temp) are not
per-sample: import_laps.py saves them once per lap in lap_context.json.

import_laps.py writes these files; everything else reads them.
"""

from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import pandas as pd

STD_COLS = ["t", "dist", "speed", "brake", "throttle", "gear", "steer", "lat_g", "long_g", "yaw_rate"]
OPTIONAL_COLS = ["rpm", "lat", "lon", "surface", "surface_material", "incidents"]
STEP_COLS = {"gear", "surface", "surface_material", "incidents"}   # whole-number values: never interpolate
# iRacing PlayerTrackSurface: 0 = off track (all wheels off), 3 = on track.
OFF_TRACK = 0
MATERIALS = {**{i: "rumble strip" for i in (11, 12, 13, 14)}, **{i: "grass" for i in (15, 16, 17, 18)},
             **{i: "dirt" for i in (19, 20, 21, 22)}, 23: "sand", 24: "gravel", 25: "gravel",
             26: "grasscrete", 27: "astroturf"}
ALL_COLS = STD_COLS + OPTIONAL_COLS

# Pedal thresholds used to decide "on" vs "off". Small values ignore sensor noise.
PEDAL_ON = 0.05
FULL_THROTTLE = 0.95
BRAKE_ZONE_GAP_M = 25.0   # brake off this long = the braking zone has ended


# ---------------------------------------------------------------- loading

def load_lap(path: Path) -> pd.DataFrame:
    df = pd.read_csv(path)
    missing = [c for c in STD_COLS if c not in df.columns]
    if missing:
        raise ValueError(f"{path.name}: missing columns {missing}")
    for c in OPTIONAL_COLS:
        if c not in df.columns:
            df[c] = np.nan
    return df[ALL_COLS]


def load_laps(folder: Path) -> dict[str, pd.DataFrame]:
    """All lap CSVs in a folder, keyed by file name without .csv."""
    laps = {p.stem: load_lap(p) for p in sorted(folder.glob("*.csv"))}
    if not laps:
        raise SystemExit(f"No lap CSVs found in {folder}")
    return laps


def reset_jumps(lap: pd.DataFrame, time_col: str = "t") -> list[float]:
    """Where an active reset (or any teleport) happened inside a lap: the distance jumps
    backward, or forward much further than the car could drive in that time. Returns the
    distances (m) just before each jump. Timing of such a lap is meaningless."""
    d = lap["dist"].values
    t = lap[time_col].values
    v = lap["speed"].values / 3.6 if "speed" in lap else np.full(len(d), 100.0)
    dd, dt = np.diff(d), np.diff(t)
    could = np.maximum(v[:-1], v[1:]) * dt * 1.5 + 30      # generous: sample gaps are fine
    return [float(d[i]) for i in np.nonzero((dd < -10) | (dd > could))[0]]


# What a staged mistake changes, per cause: the inputs to compare with your normal runs.
STAGED_SIGNS = {
    "brake_point": ["brake_on_m"], "brake_pressure": ["peak_brake", "brake_build_m"],
    "brake_release": ["brake_release_m", "brake_off_m"], "coasting": ["throttle_on_m", "brake_off_m"],
    "throttle_pickup": ["throttle_on_m"], "throttle_commit": ["full_throttle_m", "min_throttle"],
    "lift": ["min_throttle", "lift_m"], "apex_position": ["apex_m"], "rotation": ["steer_peak_deg"],
    "car_control": ["steer_corrections", "yaw_peak_dps", "peak_brake"],
}


def staged_done(run: pd.DataFrame, normal: list[pd.DataFrame], start_m: float, end_m: float,
                cause: str, raw: pd.DataFrame | None = None) -> bool | None:
    """Did you actually do the staged mistake? Inferred from telemetry, no click needed:
    yes if the corner cost clearly more time than usual, or the input the scenario changes
    differs by more than 3x its normal spread. None if there are too few normal runs, or if
    the run has a gap in its samples inside the corner (inputs there can't be trusted)."""
    if has_gap(run if raw is None else raw, start_m, end_m):   # raw = the lap as recorded,
        return None                                            # before resampling hides gaps
    if len(normal) < 3:
        return None
    t = segment_time(run, start_m, end_m)
    ts = np.array([segment_time(n, start_m, end_m) for n in normal])
    med = float(np.median(ts))
    spread = 1.4826 * float(np.median(np.abs(ts - med)))
    if t - med > max(0.1, 3 * spread):
        return True
    f_run = corner_features(segment(run, start_m, end_m))
    f_norm = [corner_features(segment(n, start_m, end_m)) for n in normal]
    for f in STAGED_SIGNS.get(cause, []):
        vals = np.array([x.get(f, np.nan) for x in f_norm], dtype=float)
        vals = vals[~np.isnan(vals)]
        v = f_run.get(f, np.nan)
        if len(vals) < 3 or v is None or v != v:
            continue
        m = float(np.median(vals))
        sp = 1.4826 * float(np.median(np.abs(vals - m)))
        if abs(v - m) > max(3 * sp, 1e-6) and abs(v - m) > 0.05 * (abs(m) + 1):
            return True
    return False


def has_gap(lap: pd.DataFrame, start_m: float, end_m: float, max_s: float = 0.5) -> bool:
    """True if samples are missing for more than max_s anywhere in the corner (edges included)."""
    t, d = lap["t"].values, lap["dist"].values
    i = max(int(np.searchsorted(d, start_m)) - 1, 0)
    j = min(int(np.searchsorted(d, end_m)) + 1, len(t))
    return len(t[i:j]) < 2 or float(np.max(np.diff(t[i:j]))) > max_s


def too_fast(times: dict[str, float], share: float = 0.97) -> set[str]:
    """Backstop for resets the jump check misses: laps faster than 97% of the median."""
    if len(times) < 3:
        return set()
    med = float(np.median(list(times.values())))
    return {k for k, t in times.items() if t < share * med}


def load_context(folder: Path) -> dict[str, dict]:
    """Per-lap conditions (fuel, tires, temps), if import_laps.py saved them."""
    p = Path(folder) / "lap_context.json"
    return json.loads(p.read_text()) if p.exists() else {}


def load_track(path: Path) -> dict:
    track = json.loads(Path(path).read_text())
    for cx in track["complexes"]:
        for c in cx["corners"]:
            if not (cx["start_m"] <= c["start_m"] < c["end_m"] <= cx["end_m"]):
                raise SystemExit(
                    f"Corner {c['name']} must sit inside complex {cx['name']} "
                    f"({cx['start_m']}-{cx['end_m']} m)"
                )
    return track


# ---------------------------------------------------------------- resampling

def resample_by_distance(df: pd.DataFrame, step: float = 1.0) -> pd.DataFrame:
    """Put a lap on a fixed distance grid (default every 1 m).

    Telemetry is sampled in time (60 Hz), so two laps have samples at different
    places on track. Comparing them meter by meter needs a common grid.
    """
    df = df.sort_values("t")
    # Keep only samples where distance moves forward (drops resets and jitter).
    df = df[df["dist"] > df["dist"].cummax().shift(fill_value=-1)]
    grid = np.arange(np.ceil(df["dist"].iloc[0]), np.floor(df["dist"].iloc[-1]) + 1e-9, step)
    out = {"dist": grid}
    for col in ALL_COLS:
        if col == "dist":
            continue
        if col in STEP_COLS:
            # Step values (gear, track surface, incident count): take the last known value.
            idx = np.searchsorted(df["dist"].values, grid, side="right") - 1
            out[col] = df[col].values[np.clip(idx, 0, len(df) - 1)]
        else:
            out[col] = np.interp(grid, df["dist"].values, df[col].values)
    return pd.DataFrame(out)


def segment(lap: pd.DataFrame, start_m: float, end_m: float) -> pd.DataFrame:
    return lap[(lap["dist"] >= start_m) & (lap["dist"] <= end_m)].reset_index(drop=True)


def segment_time(lap: pd.DataFrame, start_m: float, end_m: float) -> float:
    """Seconds spent between two track positions."""
    t = np.interp([start_m, end_m], lap["dist"].values, lap["t"].values)
    return float(t[1] - t[0])


def lap_time(lap: pd.DataFrame) -> float:
    return float(lap["t"].iloc[-1] - lap["t"].iloc[0])


# ---------------------------------------------------------------- features

def corner_features(seg: pd.DataFrame) -> dict:
    """Describe how one corner was driven, using only the inputs and their results.

    Positions are meters from the corner's start_m, so they line up across laps.
    """
    d = seg["dist"].values - seg["dist"].values[0]
    v, brake, thr = seg["speed"].values, seg["brake"].values, seg["throttle"].values
    steer, yaw, lat = seg["steer"].values, seg["yaw_rate"].values, seg["lat_g"].values
    n = len(seg)
    f: dict[str, float] = {}

    # --- braking
    on = np.flatnonzero(brake > PEDAL_ON)
    if on.size:
        # only this corner's braking zone: corners run brake to brake, so a lap that
        # brakes a little earlier for the next corner touches the brake near the end too
        breaks = np.flatnonzero(np.diff(d[on]) > BRAKE_ZONE_GAP_M)
        if breaks.size:
            on = on[:breaks[0] + 1]
        i_on, i_off = on[0], on[-1]
        i_peak = int(on[np.argmax(brake[on])])
        f["brake_on_m"] = d[i_on]                      # where braking starts
        f["peak_brake"] = float(brake.max())           # how hard
        f["brake_build_m"] = d[i_peak] - d[i_on]       # meters from first touch to peak
        f["brake_off_m"] = d[i_off]                    # where the trail release ends
        f["brake_release_m"] = d[i_off] - d[i_peak]    # length of the release
    else:
        i_on = i_off = 0
        for k in ["brake_on_m", "peak_brake", "brake_build_m", "brake_off_m", "brake_release_m"]:
            f[k] = np.nan

    # --- speed and apex
    i_min = int(np.argmin(v))
    f["entry_kmh"] = v[0]
    f["min_kmh"] = v[i_min]
    f["apex_m"] = d[i_min]                             # where minimum speed happens
    f["exit_kmh"] = v[-1]

    # --- rotation: steering needed per g of cornering at the apex, and corrections
    f["steer_peak_deg"] = float(np.abs(steer).max())
    f["steer_per_g_apex"] = float(abs(steer[i_min]) / max(abs(lat[i_min]), 0.1))
    f["yaw_peak_dps"] = float(np.abs(yaw).max())
    dsteer = np.diff(steer)
    big = dsteer[np.abs(dsteer) > 0.3]                 # ignore tiny wobbles (deg per meter)
    f["steer_corrections"] = int(np.sum(np.diff(np.sign(big)) != 0)) if big.size > 1 else 0
    f["peak_lat_g"] = float(np.abs(lat).max())

    # --- throttle
    after = np.arange(n) > (i_off if on.size else i_min)
    pick = np.flatnonzero(after & (thr > PEDAL_ON))
    if pick.size:
        i_pick = pick[0]
        f["throttle_on_m"] = d[i_pick]
        full = np.flatnonzero((np.arange(n) >= i_pick) & (thr >= FULL_THROTTLE))
        i_full = full[0] if full.size else n - 1
        f["full_throttle_m"] = d[i_full] if full.size else np.nan
        ramp = thr[i_pick:i_full + 1]
        f["throttle_lift"] = float((np.maximum.accumulate(ramp) - ramp).max()) if ramp.size else 0.0
    else:
        i_full = n - 1
        f["throttle_on_m"] = f["full_throttle_m"] = np.nan
        f["throttle_lift"] = 0.0

    # --- lift without braking (fast corners): throttle eased, brake never used
    f["min_throttle"] = float(np.nanmin(thr)) if n else np.nan
    lifting = (thr < 0.95) & (brake <= PEDAL_ON)
    f["lift_m"] = float(lifting.sum() * (d[1] - d[0])) if (n > 1 and not on.size) else 0.0

    # --- coasting: both pedals off between first braking and full throttle
    lo = i_on if on.size else 0
    coast = (brake[lo:i_full + 1] <= PEDAL_ON) & (thr[lo:i_full + 1] <= PEDAL_ON)
    step = d[1] - d[0] if n > 1 else 1.0
    f["coast_m"] = float(coast.sum() * step)

    # --- gear
    f["gear_apex"] = int(seg["gear"].values[i_min])
    f["min_gear"] = int(seg["gear"].min())

    # --- engine: revs at the apex, and where the first upshift after the apex happens
    rpm = seg["rpm"].values
    f["rpm_apex"] = float(rpm[i_min]) if not np.isnan(rpm[i_min]) else np.nan
    gears = seg["gear"].values
    up = np.flatnonzero((np.arange(n - 1) >= i_min) & (np.diff(gears) > 0))
    f["upshift_m"] = d[up[0] + 1] if up.size else np.nan
    return f


# ---------------------------------------------------------------- line (needs GPS)

def _xy(seg: pd.DataFrame, lat0: float, lon0: float) -> np.ndarray:
    """GPS degrees to local meters (fine over a few km)."""
    x = (seg["lon"].values - lon0) * 111_320 * np.cos(np.radians(lat0))
    y = (seg["lat"].values - lat0) * 110_540
    return np.column_stack([x, y])


def line_features(run: pd.DataFrame, ref: pd.DataFrame, ref_apex_m: float) -> dict:
    """Where the car is on track compared with the reference, in meters.

    Both segments are on the same 1 m grid of lap distance, so row i of each is the
    same point of progress round the lap. The gap between the two GPS positions at
    that point, measured sideways to the reference's direction, is the line offset.
    Positive = closer to the inside of the corner than the reference.
    """
    keys = ["line_entry_m", "line_apex_m", "line_exit_m", "line_max_m"]
    m = min(len(run), len(ref))
    if m < 10 or run[["lat", "lon"]].isna().any().any() or ref[["lat", "lon"]].isna().any().any():
        return {k: np.nan for k in keys}
    lat0, lon0 = float(ref["lat"].iloc[0]), float(ref["lon"].iloc[0])
    a, b = _xy(run.iloc[:m], lat0, lon0), _xy(ref.iloc[:m], lat0, lon0)
    heading = np.gradient(b, axis=0)
    heading /= np.maximum(np.linalg.norm(heading, axis=1, keepdims=True), 1e-9)
    gap = a - b
    side = heading[:, 0] * gap[:, 1] - heading[:, 1] * gap[:, 0]   # + = left of reference
    turn = np.sign(np.sum(heading[:-1, 0] * heading[1:, 1] - heading[:-1, 1] * heading[1:, 0]))
    inside = side * (turn if turn != 0 else 1.0)                    # + = toward the inside
    i_apex = int(np.clip(round(ref_apex_m), 0, m - 1))
    i_in = min(int(m * 0.15), m - 1)
    return {
        "line_entry_m": float(inside[i_in]),
        "line_apex_m": float(inside[i_apex]),
        "line_exit_m": float(inside[-1]),
        "line_max_m": float(inside[np.argmax(np.abs(inside))]),
    }


def excluded_laps(folder: Path) -> set[str]:
    """Laps not to use as normal data: staged experiments and warm-up laps."""
    folder = Path(folder)
    out: set[str] = set()
    p = folder / "experiments.json"
    if p.exists():
        out |= set(json.loads(p.read_text()))
    for lap, ctx in load_context(folder).items():
        if ctx.get("warmup"):
            out.add(lap)
    return out


def gap_features(run: pd.DataFrame, ref: pd.DataFrame, start_m: float, end_m: float, apex_m: float) -> dict:
    """Time gap to the reference through one corner, zeroed at the corner start.
    gap_grows_at_m: meters from corner start where a quarter of the corner's loss has built up."""
    grid = np.arange(start_m, end_m + 1)
    gap = np.interp(grid, run["dist"], run["t"]) - np.interp(grid, ref["dist"], ref["t"])
    gap = gap - gap[0]
    final = float(gap[-1])
    apex_i = int(np.clip(round(apex_m), 0, len(gap) - 1)) if apex_m == apex_m else len(gap) // 2
    grows = np.nan
    if final > 0.005:
        idx = np.nonzero(gap >= 0.25 * final)[0]
        grows = float(idx[0]) if idx.size else np.nan
    return {"gap_apex_s": round(float(gap[apex_i]), 3), "gap_exit_s": round(final, 3), "gap_grows_at_m": grows}


INCIDENT_KINDS = {1: "off track (1x)", 2: "loss of control (2x)", 4: "contact (4x)"}


def incident_events(lap: pd.DataFrame) -> list[dict]:
    """Where iRacing's incident count went up. A 1x is an off-track even when the
    track-surface flag misses it (seen at Daytona's bus stop on Dec 14)."""
    if "incidents" not in lap or lap["incidents"].isna().all():
        return []
    inc = lap["incidents"].ffill().values
    d = lap["dist"].values
    out = []
    for i in np.nonzero(np.diff(inc) > 0)[0]:
        add = int(inc[i + 1] - inc[i])
        out.append({"start_m": float(d[i + 1]), "end_m": float(d[i + 1]), "surface": INCIDENT_KINDS.get(add, f"incident ({add}x)"),
                    "duration_s": None, "incident": add})
    return out


def offtrack_events(lap: pd.DataFrame) -> list[dict]:
    """Stretches where iRacing says the car was off track, plus incident-count jumps
    that the surface flag missed."""
    events = _surface_events(lap)
    for e in incident_events(lap):
        if not any(abs(e["start_m"] - x["end_m"]) < 300 for x in events):   # not already seen as an off
            events.append(e)
    return sorted(events, key=lambda e: e["start_m"])


def _surface_events(lap: pd.DataFrame) -> list[dict]:
    if "surface" not in lap or lap["surface"].isna().all():
        return []
    off = (lap["surface"] == OFF_TRACK).values
    events, i = [], 0
    d = lap["dist"].values
    mat = lap["surface_material"].values if "surface_material" in lap else np.full(len(lap), np.nan)
    while i < len(off):
        if off[i]:
            j = i
            while j + 1 < len(off) and off[j + 1]:
                j += 1
            m = pd.Series(mat[i:j + 1]).dropna()
            kind = MATERIALS.get(int(m.mode().iloc[0]), "off track") if len(m) else "off track"
            dur = float(lap["t"].values[j] - lap["t"].values[i]) if "t" in lap else np.nan
            events.append({"start_m": float(d[i]), "end_m": float(d[j]), "surface": kind, "duration_s": round(dur, 2)})
            i = j + 1
        else:
            i += 1
    return events


def offtrack_policy(folder_or_kit: Path | None = None) -> tuple[str, float]:
    """From checklist.json. 'incidents' (default): an off that costs no incident points is
    legal track use, so the lap stays clean (tagged track limits); only incident points make
    it a mistake. 'allow_short': offs up to offtrack_short_s seconds are allowed. 'strict':
    any off is a mistake."""
    p = Path(__file__).parent / "checklist.json"
    t = json.loads(p.read_text()).get("targets", {}) if p.exists() else {}
    return t.get("offtrack_policy", "incidents"), float(t.get("offtrack_short_s", 0.3))


def lap_offtrack_kind(ctx: dict, policy: tuple[str, float]) -> str:
    """'' = no off-track, 'track_limits' = offs the policy allows, 'mistake' = otherwise."""
    offs = ctx.get("offtracks", [])
    if not offs:
        return ""
    mode, short = policy
    if mode == "incidents":
        added = ctx.get("incidents_added")
        costly = added > 0 if added is not None else any(e.get("incident") for e in offs)
        return "mistake" if costly else "track_limits"
    if mode == "allow_short" and all((e.get("duration_s") or 99) <= short for e in offs):
        return "track_limits"
    return "mistake"
