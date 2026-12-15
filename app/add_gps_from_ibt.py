"""Fill GPS (lat, lon) in a session's lap files from iRacing's .ibt disk telemetry.

The live feed has no GPS; the .ibt does. Both use the same session clock, so each lap
is matched by time (replay_index.json gives each lap's start).

    .venv\\Scripts\\python app/add_gps_from_ibt.py laps\\session_2026-12-14_1540
    .venv\\Scripts\\python app/add_gps_from_ibt.py laps\\session_... --ibt "path\\to\\file.ibt"

Without --ibt it picks the newest .ibt in Documents\\iRacing\\telemetry that covers the session.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path

import numpy as np
import pandas as pd

TELEMETRY_DIR = Path.home() / "Documents" / "iRacing" / "telemetry"


def read_ibt(path: Path) -> pd.DataFrame:
    import irsdk
    ibt = irsdk.IBT()
    ibt.open(str(path))
    try:
        cols = {"t": "SessionTime", "lat": "Lat", "lon": "Lon", "speed_ms": "Speed", "sess": "SessionNum"}
        data = {k: np.asarray(ibt.get_all(v), dtype=float) for k, v in cols.items()
                if v in ibt.var_headers_names}
    finally:
        ibt.close()
    return pd.DataFrame(data)


def find_ibt(starts: list[float], folder: Path = TELEMETRY_DIR) -> Path | None:
    """Newest .ibt whose time range covers the session's laps."""
    if not folder.exists():
        return None
    for p in sorted(folder.glob("*.ibt"), key=lambda p: p.stat().st_mtime, reverse=True)[:5]:
        try:
            t = read_ibt(p)["t"]
        except Exception:
            continue
        if t.min() - 1 <= min(starts) and max(starts) <= t.max():
            return p
    return None


def merge(session: Path, ibt_path: Path | None = None) -> str:
    index = json.loads((session / "replay_index.json").read_text())
    if ibt_path is None:
        ibt_path = find_ibt([v["lap_start_s"] for v in index.values()])
        if ibt_path is None:
            return "No matching .ibt found (is iRacing disk telemetry on? Alt+L)."
    ibt = read_ibt(ibt_path)
    ibt = ibt[(ibt["lat"] != 0) | (ibt["lon"] != 0)]
    done, checks = 0, []
    for name, info in index.items():
        f = session / f"{name}.csv"
        if not f.exists():
            continue
        lap = pd.read_csv(f)
        if "sess" in ibt and info.get("session_num") is not None:
            src = ibt[ibt["sess"] == info["session_num"]]
        else:
            src = ibt
        t_abs = info["lap_start_s"] + lap["t"].values
        inside = (t_abs >= src["t"].min()) & (t_abs <= src["t"].max())
        if not inside.any():
            continue
        for c in ("lat", "lon"):
            v = np.interp(t_abs, src["t"].values, src[c].values)
            lap[c] = np.where(inside, v, np.nan)
        # sanity check: .ibt speed should match the logged speed at the same moments
        sp = np.interp(t_abs, src["t"].values, src["speed_ms"].values) * 3.6
        checks.append(float(np.nanmedian(np.abs(sp[inside] - lap["speed"].values[inside]))))
        lap.to_csv(f, index=False)
        done += 1
    worst = max(checks) if checks else float("nan")
    ok = "OK" if worst < 2 else "CHECK: speeds disagree, files may not match"
    return f"GPS added to {done} laps from {ibt_path.name} (speed match within {worst:.1f} km/h: {ok})."


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("session", type=Path)
    ap.add_argument("--ibt", type=Path)
    a = ap.parse_args()
    print(merge(a.session, a.ibt))


if __name__ == "__main__":
    main()
