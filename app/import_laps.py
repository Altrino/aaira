"""Turn raw telemetry into one standard CSV per complete lap.

Two sources:

  iRacing .ibt file (read with libibt if installed, otherwise pyirsdk):
      python app/import_laps.py ibt  path/to/session.ibt  laps/my_session

  A CSV per lap (for example a Garage 61 export), with a column map:
      python app/import_laps.py csv  path/to/exports/  laps/g61_session  --map garage61_columns.json

The column map says which source column feeds each standard column and how to
scale it to the standard unit (see lap_tools.py). Example garage61_columns.json:

  {"t": {"col": "Time", "scale": 1},
   "dist": {"col": "LapDist", "scale": 1},
   "speed": {"col": "Speed", "scale": 3.6},          m/s -> km/h
   ...}

Leave "t" out if the export has no time column: time is then rebuilt from
distance and speed.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

import numpy as np
import pandas as pd

from lap_tools import ALL_COLS, OPTIONAL_COLS, STD_COLS

G = 9.80665

# iRacing channel -> (standard column, scale to standard unit)
IBT_CHANNELS = {
    "LapDist": ("dist", 1.0),
    "Speed": ("speed", 3.6),                      # m/s -> km/h
    "Brake": ("brake", 1.0),
    "Throttle": ("throttle", 1.0),
    "Gear": ("gear", 1.0),
    "SteeringWheelAngle": ("steer", 180 / np.pi),  # rad -> deg
    "LatAccel": ("lat_g", 1 / G),                  # m/s^2 -> g
    "LongAccel": ("long_g", 1 / G),
    "YawRate": ("yaw_rate", 180 / np.pi),          # rad/s -> deg/s
}
# Kept when the file has them; laps still work without.
IBT_OPTIONAL = {
    "RPM": ("rpm", 1.0),
    "Lat": ("lat", 1.0),
    "Lon": ("lon", 1.0),
    "PlayerTrackSurface": ("surface", 1.0),
    "PlayerTrackSurfaceMaterial": ("surface_material", 1.0),
    "PlayerCarMyIncidentCount": ("incidents", 1.0),
    "BrakeABSactive": ("abs", 1.0),
}
# Slow-changing conditions: saved once per lap (start and end) in lap_context.json.
IBT_CONTEXT = [
    "FuelLevel", "TrackTempCrew", "TrackTemp", "AirTemp",
    "LFwearM", "RFwearM", "LRwearM", "RRwearM",
    "LFtempCM", "RFtempCM", "LRtempCM", "RRtempCM",
]


def complete_laps(laps: list[pd.DataFrame], min_coverage: float = 0.98) -> list[int]:
    """Indexes of laps that run from the line all the way round.

    Out-laps, in-laps and laps cut short start late or stop early, so they are dropped.
    """
    if not laps:
        return []
    length = max(l["dist"].max() for l in laps)
    keep = []
    for i, l in enumerate(laps):
        if len(l) < 100:
            continue
        if l["dist"].iloc[0] < 50 and l["dist"].max() > min_coverage * length:
            keep.append(i)
    return keep


def _read_ibt(path: Path) -> tuple[pd.DataFrame, dict]:
    """Raw channels as a table with t_abs (seconds). Uses libibt if installed, else pyirsdk."""
    extra = list(IBT_OPTIONAL) + IBT_CONTEXT + ["Lap", "OnPitRoad"]
    try:
        from libibt import ibt
    except ImportError:
        ibt = None
    if ibt is not None:
        log = ibt(str(path))
        names = set(log.channels)
        missing = [c for c in IBT_CHANNELS if c not in names]
        if missing:
            raise SystemExit(f"Channels missing from this .ibt: {missing}")
        wanted = [c for c in list(IBT_CHANNELS) + extra if c in names]
        df = log.select_channels(wanted).get_channels_as_table().to_pandas()
        df["t_abs"] = df["timecodes"] / 1000.0
        return df, {k: v for k, v in log.metadata.items() if isinstance(v, (str, int, float))}

    import irsdk  # pyirsdk: always installed with the kit
    f = irsdk.IBT()
    f.open(str(path))
    try:
        names = set(f.var_headers_names or [])
        missing = [c for c in IBT_CHANNELS if c not in names]
        if missing:
            raise SystemExit(f"Channels missing from this .ibt: {missing}")
        cols = {c: f.get_all(c) for c in list(IBT_CHANNELS) + extra + ["SessionTime"] if c in names}
    finally:
        f.close()
    df = pd.DataFrame(cols)
    df["t_abs"] = df["SessionTime"].astype(float)
    return df, {"reader": "pyirsdk"}


def from_ibt(path: Path) -> tuple[list[pd.DataFrame], dict]:
    df, meta = _read_ibt(path)

    out = pd.DataFrame({"t_abs": df["t_abs"], "lap_no": df["Lap"]})
    for ch, (col, scale) in {**IBT_CHANNELS, **IBT_OPTIONAL}.items():
        out[col] = df[ch].astype(float) * scale if ch in df else np.nan
    ctx_cols = [c for c in IBT_CONTEXT if c in df]
    for c in ctx_cols:
        out[c] = df[c].astype(float)
    if "OnPitRoad" in df:
        out["pit"] = df["OnPitRoad"].astype(bool)
    missing_opt = [c for c in IBT_OPTIONAL if c not in df]
    if missing_opt:
        print(f"Note: no {missing_opt} in this file; those columns stay blank.")

    laps, contexts = [], []
    for _, g in out.groupby("lap_no", sort=True):
        if "pit" in g and g["pit"].any():
            continue
        g = g.copy()
        g["t"] = g["t_abs"] - g["t_abs"].iloc[0]
        laps.append(g[ALL_COLS].reset_index(drop=True))
        contexts.append(lap_context(g, ctx_cols))
    meta["_contexts"] = contexts
    return laps, meta


def lap_context(g: pd.DataFrame, cols: list[str]) -> dict:
    """One summary per lap for slow-changing conditions."""
    ctx = {}
    for c in cols:
        v = g[c].dropna()
        if v.empty:
            continue
        ctx[f"{c}_start"] = round(float(v.iloc[0]), 3)
        ctx[f"{c}_end"] = round(float(v.iloc[-1]), 3)
    if "FuelLevel" in cols and "FuelLevel_start" in ctx:
        ctx["fuel_used"] = round(ctx["FuelLevel_start"] - ctx["FuelLevel_end"], 3)
    return ctx


def from_csv_folder(folder: Path, mapping: dict) -> tuple[list[pd.DataFrame], dict]:
    laps = []
    for p in sorted(folder.glob("*.csv")):
        raw = pd.read_csv(p)
        lap = pd.DataFrame()
        for col in ALL_COLS:
            if col in mapping:
                src = mapping[col]
                lap[col] = raw[src["col"]].astype(float) * src.get("scale", 1.0)
        if "t" not in lap:
            # Rebuild time: each meter takes 1 / speed seconds.
            v_ms = np.maximum(lap["speed"].values / 3.6, 1.0)
            dd = np.diff(lap["dist"].values, prepend=lap["dist"].values[0])
            lap["t"] = np.cumsum(np.maximum(dd, 0) / v_ms)
        missing = [c for c in STD_COLS if c not in lap]
        if missing:
            raise SystemExit(f"{p.name}: map has no source for {missing}")
        for c in OPTIONAL_COLS:
            if c not in lap:
                lap[c] = np.nan
        laps.append(lap[ALL_COLS])
    return laps, {"source": str(folder)}


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("kind", choices=["ibt", "csv"])
    ap.add_argument("source", type=Path)
    ap.add_argument("out", type=Path, help="folder to write lap CSVs into")
    ap.add_argument("--map", type=Path, help="column map JSON (csv mode)")
    args = ap.parse_args()

    if args.kind == "ibt":
        laps, meta = from_ibt(args.source)
    else:
        if not args.map:
            raise SystemExit("csv mode needs --map")
        laps, meta = from_csv_folder(args.source, json.loads(args.map.read_text()))

    keep = complete_laps(laps)
    args.out.mkdir(parents=True, exist_ok=True)
    session = args.out.name
    contexts = meta.pop("_contexts", [])
    lap_ctx = {}
    for n, i in enumerate(keep, start=1):
        name = f"{session}_lap{n:02d}"
        laps[i].to_csv(args.out / f"{name}.csv", index=False)
        if contexts:
            lap_ctx[name] = contexts[i]
    (args.out / "session_meta.json").write_text(json.dumps(meta, indent=2, default=str))
    (args.out / "lap_context.json").write_text(json.dumps(lap_ctx, indent=2))
    print(f"Wrote {len(keep)} complete laps (of {len(laps)}) to {args.out}")


if __name__ == "__main__":
    main()
