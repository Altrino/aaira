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
import re
from pathlib import Path

import numpy as np
import pandas as pd

STD_COLS = ["t", "dist", "speed", "brake", "throttle", "gear", "steer", "lat_g", "long_g", "yaw_rate"]
OPTIONAL_COLS = ["rpm", "lat", "lon", "surface", "surface_material", "incidents", "abs"]   # abs: 1 while ABS cuts brake pressure
STEP_COLS = {"gear", "surface", "surface_material", "incidents", "abs"}   # whole-number values: never interpolate
# iRacing PlayerTrackSurface: 0 = off track (all wheels off), 3 = on track.
OFF_TRACK = 0
MATERIALS = {**{i: "rumble strip" for i in (11, 12, 13, 14)}, **{i: "grass" for i in (15, 16, 17, 18)},
             **{i: "dirt" for i in (19, 20, 21, 22)}, 23: "sand", 24: "gravel", 25: "gravel",
             26: "grasscrete", 27: "astroturf"}
ALL_COLS = STD_COLS + OPTIONAL_COLS

# Pedal thresholds used to decide "on" vs "off". Small values ignore sensor noise.
PEDAL_ON = 0.05
BRAKE_OFF = 0.005         # coasting only: any brake above this, even a light trail, is not coasting
FULL_THROTTLE = 0.95
BRAKE_ZONE_GAP_M = 25.0   # brake off this long = the braking zone has ended

# Grip use: how much of the car's grip a run used, compared with the most this car has
# shown in the same corner, at the same speed and in the same direction (braking,
# cornering, accelerating). Per corner, because camber and elevation change the grip there.
GRIP_SPEED_BAND_KMH = 30.0   # the limit is kept per speed band (aero adds grip with speed)
GRIP_DIR_BINS = 12           # directions from full braking (-90 deg) through cornering (0) to accelerating (+90)
GRIP_PCT = 98                # the limit = 98th percentile, so a kerb strike or a spike doesn't set it
GRIP_MIN_SAMPLES = 30        # fewer samples in a speed/direction cell: borrow the next speed band
GRIP_SMOOTH_M = 7            # meters of smoothing on the g channels (kerbs and bumps make spikes)
GRIP_TURNING_G = 0.5         # sideways g above this = still turning (end of the corner's grip part)
GRIP_FULL_THROTTLE = 0.98   # throttle at or above this = power-limited, end of the grip part
GRIP_WINDOW_M = 20           # length of the stretch reported as "least grip used"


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


# A video lap's clock is exact only at the lines the screen shows (lap and sector times). Between them its
# position is estimated, so a corner's time is no better than this, whatever the lap's own file says. Measured
# Dec 22 by placing the pro's car from the scenery: corner gaps moved 0.03 s typically, 0.06 s at worst.
VIDEO_TIME_ERROR_S = 0.03
TOO_CLOSE_X = 2.0      # +/- this many times a video lap's typical error = its rough 95% range; a difference
                       # counts only when that range leaves out zero


def lap_source(path: Path | None) -> dict:
    """Where a lap's numbers come from. Laps read from a video carry <lap>.source.json next to
    the csv: {"source": "video", "name", "error": {input: typical error}, "time_error_s",
    "phase_error_s" (part of a corner),
    "line_error": [[dist_m, error_m], ...], "not_measured": [inputs the video can't show],
    "tested_on": "3 of your laps with telemetry"}.
    No such file = recorded telemetry."""
    p = Path(path).with_suffix(".source.json") if path else None
    if p is None or not p.exists():
        return {"source": "telemetry"}
    return json.loads(p.read_text(encoding="utf-8"))


def time_error(source: dict, key: str = "time_error_s") -> float:
    """Typical error (s) of a corner's time, or of a part of it (key "phase_error_s"), from a video lap. 0 for telemetry."""
    if source.get("source") != "video":
        return 0.0
    return max(float(source.get(key) or source.get("time_error_s") or 0), VIDEO_TIME_ERROR_S)


def line_error(source: dict, start_m: float, end_m: float) -> float | None:
    """Typical (median) sideways error (m) of a video lap's line in one corner, so a long straight after
    the corner with nothing to match doesn't count against it; None = the line isn't known."""
    e = [x[1] for x in source.get("line_error") or [] if start_m <= x[0] <= end_m]
    return float(np.median(e)) if e else None


def line_feature_errors(source: dict, start_m: float, end_m: float, ref_apex_m: float | None) -> dict:
    """The line error where each line_* feature is measured: entry, slowest point, exit (see
    line_features), and the worst in the corner for the biggest gap. Empty = not known."""
    pts = [x for x in source.get("line_error") or [] if start_m - 25 <= x[0] <= end_m + 25]
    if not pts:
        return {}
    d, e = [x[0] for x in pts], [x[1] for x in pts]
    at = lambda m: float(np.interp(m, d, e))
    apex = start_m + (ref_apex_m if ref_apex_m is not None and ref_apex_m == ref_apex_m else (end_m - start_m) / 2)
    return {"line_entry_m": at(start_m + 0.15 * (end_m - start_m)), "line_apex_m": at(apex),
            "line_exit_m": at(end_m), "line_max_m": float(max(e))}


LINE_GOOD_M = 0.5      # accuracy score: the share of the lap whose line is placed this well
LINE_ROUGH_M = 1.0     # a corner whose line error is above this is not worth judging the line in


def video_score(source: dict, corners: list[dict]) -> dict:
    """How far to trust a lap read from video: % of the lap with the line within LINE_GOOD_M, the
    corners where the line is rough, and the typical input errors. Empty for telemetry."""
    if source.get("source") != "video":
        return {}
    e = [x[1] for x in source.get("line_error") or []]
    per = {c["name"]: line_error(source, c["start_m"], c["end_m"]) for c in corners}
    err = source.get("error") or {}
    return {"line_pct": round(100 * sum(x <= LINE_GOOD_M for x in e) / len(e)) if e else None,
            "rough": [n for n, x in per.items() if x is None or x > LINE_ROUGH_M],
            "time_s": time_error(source),
            "brake_m": err.get("brake_on_m"), "throttle_m": err.get("throttle_on_m"), "min_kmh": err.get("min_kmh"),
            "tested_on": source.get("tested_on", "")}


def load_laps(folder: Path) -> dict[str, pd.DataFrame]:
    """All lap CSVs in a folder, keyed by file name without .csv. Active-reset tries
    (<session>_tryNN.csv) are not laps and stay out."""
    laps = {p.stem: load_lap(p) for p in sorted(folder.glob("*.csv")) if "_try" not in p.stem}
    if not laps:
        raise SystemExit(f"No lap CSVs found in {folder}")
    return laps


def jump_rows(lap: pd.DataFrame, time_col: str = "t") -> list[int]:
    """The rows just before each active reset (or any teleport) inside a lap: the distance jumps
    backward, or forward much further than the car could drive in that time."""
    d = lap["dist"].values
    t = lap[time_col].values
    v = lap["speed"].values / 3.6 if "speed" in lap else np.full(len(d), 100.0)
    dd, dt = np.diff(d), np.diff(t)
    could = np.maximum(v[:-1], v[1:]) * dt * 1.5 + 30      # generous: sample gaps are fine
    return [int(i) for i in np.nonzero((dd < -10) | (dd > could))[0]]


def reset_jumps(lap: pd.DataFrame, time_col: str = "t") -> list[float]:
    """Where the resets in a lap happened: the distances (m) just before each jump.
    Timing of such a lap is meaningless."""
    return [float(lap["dist"].values[i]) for i in jump_rows(lap, time_col)]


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


# ---------------------------------------------------------------- "vs your usual"

_VARIANCE_DEFAULTS = {"normal_spread_sigmas": 2.0, "outside_usual_x": 1.0, "min_laps": 3,
                      "live_inputs": {}, "live_max_reasons": 2}


def variance_settings() -> dict:
    """variance_settings.json: one definition of "normal spread" and "outside your usual",
    shared by the driving app and the labeling screen."""
    p = Path(__file__).parent / "variance_settings.json"
    try:
        return {**_VARIANCE_DEFAULTS, **json.loads(p.read_text(encoding="utf-8"))}
    except (OSError, ValueError):
        return dict(_VARIANCE_DEFAULTS)


def normal_spread(values, settings: dict | None = None) -> float | None:
    """Normal lap-to-lap spread of one number (a corner time or an input): N robust standard
    deviations over the given laps. None with too few laps."""
    s = settings or variance_settings()
    v = np.asarray([x for x in values if x is not None and x == x], dtype=float)
    if len(v) < int(s["min_laps"]):
        return None
    return float(s["normal_spread_sigmas"]) * 1.4826 * float(np.median(np.abs(v - np.median(v))))


def lift_input(run_brakes: bool, ref_brakes: bool) -> str:
    """Which lift number to compare. Every braking zone starts with a lift, so when both runs brake the
    lift point just moves with the brake point: naming it would call an earlier brake a lift. There only
    the stretch between lifting and braking is the lift's own. Without braking, the lift point is."""
    return "lift_to_brake_m" if run_brakes and ref_brakes else "throttle_off_m"


def segment(lap: pd.DataFrame, start_m: float, end_m: float) -> pd.DataFrame:
    return lap[(lap["dist"] >= start_m) & (lap["dist"] <= end_m)].reset_index(drop=True)


def segment_time(lap: pd.DataFrame, start_m: float, end_m: float) -> float:
    """Seconds spent between two track positions."""
    t = np.interp([start_m, end_m], lap["dist"].values, lap["t"].values)
    return float(t[1] - t[0])


def lap_time(lap: pd.DataFrame) -> float:
    return float(lap["t"].iloc[-1] - lap["t"].iloc[0])


# ---------------------------------------------------------------- features

def corner_features(seg: pd.DataFrame, limit: dict | None = None) -> dict:
    """Describe how one corner was driven, using only the inputs and their results.

    Positions are meters from the corner's start_m, so they line up across laps.
    With limit (from grip_limit), also how much of the car's grip was used.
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
    f["apex_m"] = d[i_min]                             # where minimum speed happens: the SLOWEST point,
                                                       # not the apex (that often comes later)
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

    # --- coasting: brake fully off and no throttle, between first braking and full throttle
    lo = i_on if on.size else 0
    coast = (brake[lo:i_full + 1] <= BRAKE_OFF) & (thr[lo:i_full + 1] <= PEDAL_ON)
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
    if limit:
        f.update(grip_features(seg, limit, i_on if on.size else 0, i_min))
    return f


# ---------------------------------------------------------------- turn-in

TURN_IN_SMOOTH = 5     # smoothing for turn-in (samples, about 1 m each)
TURN_IN_MIN_DEG = 10   # a corner needs at least this much steering to have a turn-in


def turn_in(d: np.ndarray, steer: np.ndarray, yaw: np.ndarray, i_min: int) -> float | None:
    """Where the turn starts, from steering and yaw rate together.

    Each is scaled to its peak in the corner and the two are averaged (lightly smoothed):
    steering is what you do, yaw rate is the car answering. The rise into the most turning
    before the slowest point (+20 m) runs from the least turning before it (so a lap still turning from the previous
    corner counts from where it straightened most). Turn-in is where that rise began: its
    steepest part, followed straight back down to the low point (so slow drift and small
    wiggles before the turn don't count).
    """
    if np.isnan(steer).all() or np.nanmax(np.abs(steer)) < TURN_IN_MIN_DEG:
        return None
    s = np.abs(np.nan_to_num(steer)) / np.nanmax(np.abs(steer))
    y = np.abs(np.nan_to_num(yaw))
    y = y / y.max() if y.max() > 0 else s
    k = np.ones(TURN_IN_SMOOTH) / TURN_IN_SMOOTH
    raw = np.pad((s + y) / 2, TURN_IN_SMOOTH // 2, mode="edge")     # no dip at the ends
    c = np.convolve(raw, k, mode="valid")[:len(d)]
    end = min(len(c), i_min + 20)                   # turning in happens before the slowest point
    p = int(np.argmax(c[:end]))                     # the most turning up to there
    lo = int(np.argmin(c[:p + 1]))                  # the least turning before it
    rise = c[p] - c[lo]
    if rise <= 0.05:
        return None
    a = lo + int(np.argmax(c[lo:p + 1] >= c[lo] + rise / 3))
    hi = lo + int(np.argmax(c[lo:p + 1] >= c[lo] + rise * 2 / 3))
    slope = np.gradient(c)
    m = lo + int(np.argmax(slope[lo:hi + 1]))       # steepest point of the rise
    if slope[m] <= 0:
        return float(d[a])
    m = max(m, lo)
    start = m - (c[m] - c[lo]) / slope[m]           # follow that slope back down to the low point
    return float(np.interp(np.clip(start, lo, m), np.arange(len(d)), d))


# ---------------------------------------------------------------- grip use

def _smooth_g(seg: pd.DataFrame) -> tuple[np.ndarray, np.ndarray]:
    """Sideways (always +) and forward g, median-filtered over a few meters to drop spikes."""
    lat = pd.Series(np.abs(seg["lat_g"].values)).rolling(GRIP_SMOOTH_M, center=True, min_periods=1).median().values
    lon = pd.Series(seg["long_g"].values).rolling(GRIP_SMOOTH_M, center=True, min_periods=1).median().values
    return lat, lon


def _cells(speed: np.ndarray, lat: np.ndarray, lon: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    sb = np.clip((speed // GRIP_SPEED_BAND_KMH).astype(int), 0, None)
    ang = np.degrees(np.arctan2(lon, lat))                        # -90 braking, 0 cornering, +90 accelerating
    db = np.clip(((ang + 90) / (180 / GRIP_DIR_BINS)).astype(int), 0, GRIP_DIR_BINS - 1)
    return sb, db


def grip_limit(laps: dict, start_m: float | None = None, end_m: float | None = None,
               fallback: dict | None = None) -> dict:
    """The most grip this car has shown in these laps, per speed band and direction.

    With start_m/end_m: only that stretch of track (one corner), so camber, banking,
    crests and compressions there set their own limit: an off-camber corner is not judged
    against a banked one. Cells with too few samples borrow the nearest speed band, then
    the fallback (the whole-track limit).

    Built from your own clean laps, so it is what you have already reached, not the car's
    true limit: a corner you always under-drive also lowers the limit there. Laps are on
    the 1 m grid (resample_by_distance)."""
    sp, la, lo = [], [], []
    for lap in laps.values():
        if not {"lat_g", "long_g", "speed"} <= set(lap.columns):
            continue
        if start_m is not None:
            lap = segment(lap, start_m, end_m)
            if len(lap) < GRIP_SMOOTH_M:
                continue
        a, b = _smooth_g(lap)
        sp.append(lap["speed"].values); la.append(a); lo.append(b)
    if not sp:
        return fallback or {}
    speed, lat, lon = np.concatenate(sp), np.concatenate(la), np.concatenate(lo)
    ok = ~(np.isnan(speed) | np.isnan(lat) | np.isnan(lon))
    speed, lat, lon = speed[ok], lat[ok], lon[ok]
    total = np.hypot(lat, lon)
    sb, db = _cells(speed, lat, lon)
    n_sb = max(int(sb.max()) + 1 if sb.size else 0, len((fallback or {}).get("g", [])))
    table: list[list[float | None]] = []
    for i in range(n_sb):
        row = []
        for j in range(GRIP_DIR_BINS):
            v = total[(sb == i) & (db == j)]
            row.append(round(float(np.percentile(v, GRIP_PCT)), 3) if v.size >= GRIP_MIN_SAMPLES else None)
        table.append(row)
    own = [[x is not None for x in r] for r in table]
    # cells with too few samples borrow the nearest speed band that has enough
    for j in range(GRIP_DIR_BINS):
        have = [i for i in range(n_sb) if own[i][j]]
        for i in range(n_sb):
            if table[i][j] is None and have:
                table[i][j] = table[min(have, key=lambda k: abs(k - i))][j]
            if table[i][j] is None and fallback and i < len(fallback["g"]):
                table[i][j] = fallback["g"][i][j]
    return {"speed_band_kmh": GRIP_SPEED_BAND_KMH, "dir_bins": GRIP_DIR_BINS, "percentile": GRIP_PCT,
            "laps": len(sp), "g": table}


def grip_limits_by_corner(laps: dict, track: dict, track_limit: dict) -> dict[str, dict]:
    """One grip limit per corner (see grip_limit), falling back to the whole-track limit."""
    if not track_limit:
        return {}
    return {c["name"]: grip_limit(laps, c["start_m"], c["end_m"], fallback=track_limit)
            for cx in track["complexes"] for c in cx["corners"]}


def grip_use(seg: pd.DataFrame, limit: dict) -> np.ndarray:
    """Share of the car's grip used at each sample (1.0 = at the limit; can go a bit over)."""
    lat, lon = _smooth_g(seg)
    sb, db = _cells(seg["speed"].values, lat, lon)
    g = np.array([[np.nan if x is None else x for x in r] for r in limit["g"]], dtype=float)
    sb = np.clip(sb, 0, len(g) - 1)
    lim = g[sb, db]
    return np.hypot(lat, lon) / np.where(lim > 0.05, lim, np.nan)


def grip_features(seg: pd.DataFrame, limit: dict, i_on: int, i_min: int) -> dict:
    """Grip used in the corner's grip part: from the brakes (or the corner start) to where
    the car stops turning. Entry = up to the slowest point, exit = after it.
    grip_low_m: middle of the 20 m stretch with the least grip used; grip_low_pct: how much."""
    f = {"grip_entry_pct": np.nan, "grip_exit_pct": np.nan, "grip_low_m": np.nan, "grip_low_pct": np.nan}
    if len(seg) < GRIP_WINDOW_M or not limit or not limit.get("g"):
        return f
    use = grip_use(seg, limit)
    d = seg["dist"].values - seg["dist"].values[0]
    lat, _ = _smooth_g(seg)
    # The grip part ends where the car stops turning after the slowest point, or at full
    # throttle (from there the engine, not the tires, sets the pace), whichever comes first.
    # Taking the last turning sample instead ran on through flat-out banking (Daytona).
    end = i_min
    while end + 1 < len(lat) and lat[end + 1] > GRIP_TURNING_G:
        end += 1
    if "throttle" in seg:
        full = np.flatnonzero(seg["throttle"].values[i_min:] >= GRIP_FULL_THROTTLE)
        if full.size:
            end = min(end, i_min + int(full[0]))
    if end - i_on < 3:
        return f
    entry, exit_ = use[i_on:i_min + 1], use[i_min:end + 1]
    if entry.size and not np.isnan(entry).all():
        f["grip_entry_pct"] = round(float(np.nanmean(entry)) * 100, 1)
    if exit_.size and not np.isnan(exit_).all():
        f["grip_exit_pct"] = round(float(np.nanmean(exit_)) * 100, 1)
    part = use[i_on:end + 1]
    if part.size >= GRIP_WINDOW_M:
        w = pd.Series(part).rolling(GRIP_WINDOW_M, center=True).mean().values
        if not np.isnan(w).all():
            k = int(np.nanargmin(w))
            f["grip_low_m"] = float(d[i_on + k])
            f["grip_low_pct"] = round(float(w[k]) * 100, 1)
    return f


# ---------------------------------------------------------------- line (needs GPS)

def _xy(seg: pd.DataFrame, lat0: float, lon0: float) -> np.ndarray:
    """GPS degrees to local meters (fine over a few km)."""
    x = (seg["lon"].values - lon0) * 111_320 * np.cos(np.radians(lat0))
    y = (seg["lat"].values - lat0) * 110_540
    return np.column_stack([x, y])


BEND_M = 40            # bend direction from heading change over this many meters
BEND_MIN = 0.05        # heading change (sine) below this = straight: the nearest bend's inside counts


def bend_side(xy: np.ndarray, step: float) -> np.ndarray:
    """Which side is the inside at each point of a line: +1 left, -1 right. On a straight, the nearest bend decides,
    so the way into a corner counts as that corner, not the one before."""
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
    i = np.arange(len(xy))
    after = np.minimum(np.searchsorted(clear, i), len(clear) - 1)
    before = np.maximum(after - 1, 0)
    near = np.where(np.abs(clear[before] - i) < np.abs(clear[after] - i), before, after)
    return np.sign(bend[clear[near]])


def line_features(run: pd.DataFrame, ref: pd.DataFrame, ref_apex_m: float) -> dict:
    """Where the car is on track compared with the reference, in meters.

    Both segments are on the same 1 m grid of lap distance, so row i of each is the
    same point of progress round the lap. The gap between the two GPS positions at
    that point, measured sideways to the reference's direction, is the line offset.
    Positive = closer to the inside than the reference, of the bend it is in at that point:
    in an S-shaped corner the inside changes sides.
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
    inside = side * bend_side(b, 1)                                # + = toward the inside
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


BACK_KMH = 3.0       # after an off the car is back to normal once its speed is this close to your usual,
BACK_PCT = 0.02      # or within this share of it,
BACK_OVER_M = 30     # over this many meters in a row
EXIT_LEAD_M = 30     # an off this soon after a corner starts comes from the exit before it (corners start 30 m before the brakes)


def costly_events(lap: pd.DataFrame, policy: tuple[str, float]) -> list[dict]:
    """The offs and incidents the policy doesn't allow, each from where the car left the track."""
    offs = _surface_events(lap)
    out = []
    for e in incident_events(lap):         # the points arrive a little after the car went off
        before = [x for x in offs if x["start_m"] <= e["start_m"] and e["start_m"] - x["end_m"] < 300]
        out.append({"start_m": min([x["start_m"] for x in before[-1:]] + [e["start_m"]]), "end_m": e["end_m"],
                    "contact": e["incident"] >= 4})
    if policy[0] != "incidents":
        out += [{**e, "contact": False} for e in offs if policy[0] == "strict" or (e["duration_s"] or 99) > policy[1]]
    return sorted(out, key=lambda e: e["start_m"])


def off_stretches(laps: dict[str, pd.DataFrame], context: dict, policy: tuple[str, float]) -> dict[str, list[tuple[float, float]]]:
    """Per lap, the stretches an off or incident spoiled: from where the car left the track until its speed is
    back to your usual, carried over the line into the next lap. The rest of the lap still counts (Albert, Dec 26).
    After contact the rest of the lap is out too: the car may be damaged. A lap whose incident can't be placed is
    out completely. Laps are on the 1 m grid (resample_by_distance)."""
    events = {k: costly_events(lap, policy) for k, lap in laps.items()}
    clean = [lap for k, lap in laps.items() if not events[k]] or list(laps.values())
    if not clean:
        return {}
    grid = np.arange(0.0, max(float(lap["dist"].iloc[-1]) for lap in laps.values()) + 1)
    usual = np.median([np.interp(grid, lap["dist"], lap["speed"]) for lap in clean], axis=0)

    def back_at(lap: pd.DataFrame, from_m: float) -> float | None:
        """Where the speed is back to usual, or None if not before the end of the lap."""
        d = lap["dist"].values
        u = np.interp(d, grid, usual)
        ok = (np.abs(lap["speed"].values - u) <= np.maximum(BACK_KMH, BACK_PCT * u)) & (d >= from_m)
        run = np.convolve(ok, np.ones(BACK_OVER_M), "valid") >= BACK_OVER_M
        return float(d[int(np.argmax(run))]) if run.any() else None

    out: dict[str, list[tuple[float, float]]] = {}
    carried = None                         # number of the lap that ended before the car was back to normal
    for k in sorted(laps):
        lap, end = laps[k], float(laps[k]["dist"].iloc[-1])
        number = int(m[1]) if (m := re.search(r"_lap(\d+)$", k)) else None
        bad, open_end = [], False
        if carried is not None and number == carried + 1:
            back = back_at(lap, 0.0)
            open_end = back is None
            if back != float(lap["dist"].iloc[0]):
                bad.append((0.0, end if back is None else back))
        for e in events[k]:
            back = None if e["contact"] else back_at(lap, e["end_m"])
            open_end = back is None
            bad.append((e["start_m"], end if back is None else back))
        if not events[k] and lap_offtrack_kind(context.get(k, {}), policy) == "mistake" or \
                not events[k] and policy[0] == "incidents" and (context.get(k, {}).get("incidents_added") or 0) > 0:
            bad = [(0.0, end)]             # known to have an incident, but not where
        carried = number if open_end else None
        if bad:
            out[k] = bad
    return out


def clean_times(times: dict[str, float], laps: dict[str, pd.DataFrame], bad: dict, within: float) -> list[str]:
    """Laps within this share of your fastest one. A lap with an off is judged on the rest of the lap."""
    whole = [k for k in times if not bad.get(k)] or list(times)
    best = min(whole, key=times.get)
    out = []
    for k, t in times.items():
        lost, same = 0.0, 0.0
        for a, b in _joined(bad.get(k) or []):
            lost, same = lost + segment_time(laps[k], a, b), same + segment_time(laps[best], a, b)
        rest = times[best] - same
        if rest > 1.0 and t - lost <= rest * (1 + within):
            out.append(k)
    return out


def _joined(stretches: list[tuple[float, float]]) -> list[tuple[float, float]]:
    out: list[tuple[float, float]] = []
    for a, b in sorted(stretches):
        if out and a <= out[-1][1]:
            out[-1] = (out[-1][0], max(out[-1][1], b))
        else:
            out.append((a, b))
    return out


def without_g(lap: pd.DataFrame, stretches: list[tuple[float, float]] | None) -> pd.DataFrame:
    """The lap with its g-forces blanked where an off spoiled it, so a slide never sets the grip limit."""
    if not stretches:
        return lap
    lap = lap.copy()
    for a, b in stretches:
        lap.loc[(lap["dist"] >= a - EXIT_LEAD_M) & (lap["dist"] <= b), ["lat_g", "long_g"]] = np.nan
    return lap


def spoiled(stretches: list[tuple[float, float]] | None, start_m: float, end_m: float) -> bool:
    """Did an off or incident touch this corner? (stretches: one lap's, from off_stretches)"""
    return any(a - EXIT_LEAD_M <= end_m and b >= start_m for a, b in stretches or [])
