"""Live logger: run next to iRacing and save each finished lap in the kit's standard format.

    python app/live_logger.py --out laps\\spa_session1            (every sample, 60 Hz)
    python app/live_logger.py --out laps\\spa_session1 --dynamic  (full detail in corners, 10 Hz on straights)

Leave it running. Each completed lap is written as <session>_lapNN.csv, and lap_context.json
(fuel, tires, temps) is updated, so prep_pilot.py can use the folder straight away.
Laps that touch pit road are skipped. Stop with Ctrl+C.

Build a Windows .exe (on the Windows PC):
    pip install pyirsdk pyinstaller
    pyinstaller --onefile live_logger.py          -> dist\\live_logger.exe
"""

from __future__ import annotations

import argparse
import csv
import json
import math
import time
from pathlib import Path

G = 9.80665
RAD2DEG = 180 / math.pi

# iRacing variable -> (our column, scale). Same conversions as normalize_laps.py.
CHANNELS = {
    "SessionTime": ("t_abs", 1.0),
    "LapDist": ("dist", 1.0),
    "Speed": ("speed", 3.6),
    "Brake": ("brake", 1.0),
    "Throttle": ("throttle", 1.0),
    "Gear": ("gear", 1.0),
    "SteeringWheelAngle": ("steer", RAD2DEG),
    "LatAccel": ("lat_g", 1 / G),
    "LongAccel": ("long_g", 1 / G),
    "YawRate": ("yaw_rate", RAD2DEG),
    "RPM": ("rpm", 1.0),
    "Lat": ("lat", 1.0),
    "Lon": ("lon", 1.0),
}
CONTEXT = ["FuelLevel", "TrackTempCrew", "AirTemp", "LFwearM", "RFwearM", "LRwearM", "RRwearM",
           "LFtempCM", "RFtempCM", "LRtempCM", "RRtempCM"]
COLS = ["t", "dist", "speed", "brake", "throttle", "gear", "steer", "lat_g", "long_g", "yaw_rate", "rpm", "lat", "lon"]


def busy(row: dict) -> bool:
    """True in braking zones and corners: keep every sample there in --dynamic mode."""
    return row["brake"] > 0.05 or row["throttle"] < 0.95 or abs(row["steer"]) > 15


class LapWriter:
    def __init__(self, out: Path):
        self.out = out
        out.mkdir(parents=True, exist_ok=True)
        self.n = len(list(out.glob(f"{out.name}_lap*.csv")))
        ctx_path = out / "lap_context.json"
        self.ctx = json.loads(ctx_path.read_text()) if ctx_path.exists() else {}

    def write(self, rows: list[dict], ctx_start: dict, ctx_end: dict) -> str:
        self.n += 1
        name = f"{self.out.name}_lap{self.n:02d}"
        t0 = rows[0]["t_abs"]
        with open(self.out / f"{name}.csv", "w", newline="") as f:
            w = csv.writer(f)
            w.writerow(COLS)
            for r in rows:
                r["t"] = r["t_abs"] - t0
                w.writerow([r.get(c, "") for c in COLS])
        ctx = {f"{k}_start": v for k, v in ctx_start.items()}
        ctx.update({f"{k}_end": v for k, v in ctx_end.items()})
        if "FuelLevel" in ctx_start and "FuelLevel" in ctx_end:
            ctx["fuel_used"] = round(ctx_start["FuelLevel"] - ctx_end["FuelLevel"], 3)
        self.ctx[name] = ctx
        (self.out / "lap_context.json").write_text(json.dumps(self.ctx, indent=2))
        return name


def read_row(ir) -> dict:
    row = {}
    for var, (col, scale) in CHANNELS.items():
        v = ir[var]
        row[col] = "" if v is None else float(v) * scale
    return row


def read_context(ir) -> dict:
    out = {}
    for var in CONTEXT:
        v = ir[var]
        if v is not None:
            out[var] = round(float(v), 3)
    return out


def track_length_m(ir) -> float | None:
    try:
        text = ir["WeekendInfo"]["TrackLength"]          # e.g. "7.00 km"
        return float(text.split()[0]) * 1000
    except Exception:
        return None


def complete(rows: list[dict], length: float | None) -> bool:
    """Started at the line and reached (almost) the end: not an out-lap or a lap joined midway."""
    if len(rows) < 100 or rows[0]["dist"] == "" or rows[0]["dist"] > 50:
        return False
    return length is None or rows[-1]["dist"] > 0.97 * length


def run(ir, out: Path, dynamic: bool, straight_every: int = 6) -> None:
    writer = LapWriter(out)
    length = None
    rows: list[dict] = []
    lap_no, on_pit, ctx_start, tick = None, False, {}, 0
    print("Waiting for iRacing...")
    while True:
        if not (ir.is_initialized and ir.is_connected):
            ir.startup()
            if not (ir.is_initialized and ir.is_connected):
                time.sleep(1)
                continue
            length = track_length_m(ir)
            print(f"Connected. Track length: {length} m")
        ir.freeze_var_buffer_latest()          # waits for the next 60 Hz sample
        lap = ir["Lap"]
        if lap is None or ir["IsOnTrack"] is False:
            continue
        if lap != lap_no:                      # crossed the line: close the previous lap
            if rows and not on_pit and lap_no is not None and complete(rows, length):
                name = writer.write(rows, ctx_start, read_context(ir))
                print(f"Saved {name}: {rows[-1]['t_abs'] - rows[0]['t_abs']:.3f} s")
            rows, on_pit, lap_no, ctx_start, tick = [], False, lap, read_context(ir), 0
        on_pit = on_pit or bool(ir["OnPitRoad"])
        row = read_row(ir)
        tick += 1
        if not dynamic or busy(row) or tick % straight_every == 0:
            rows.append(row)


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--out", type=Path, required=True, help="folder for this session's laps")
    ap.add_argument("--dynamic", action="store_true", help="full detail in corners, 10 Hz on straights")
    args = ap.parse_args()

    import irsdk  # pip install pyirsdk (Windows only: reads iRacing's shared memory)

    ir = irsdk.IRSDK()
    try:
        run(ir, args.out, args.dynamic)
    except KeyboardInterrupt:
        print("Stopped. Unfinished lap discarded.")
    finally:
        ir.shutdown()


if __name__ == "__main__":
    main()
