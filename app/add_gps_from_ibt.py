"""Fill GPS (lat, lon) and ABS in a session's lap files from iRacing's .ibt disk telemetry.

The live feed has no GPS; the .ibt does. Both use the same session clock, so each lap
is matched by time (replay_index.json gives each lap's start).

    .venv\\Scripts\\python app/add_gps_from_ibt.py laps\\session_2026-12-14_1540
    .venv\\Scripts\\python app/add_gps_from_ibt.py laps\\session_... --ibt "path\\to\\file.ibt"

Without --ibt it uses every .ibt in Documents\\iRacing\\telemetry from the session (iRacing starts
a new file each time you leave and re-enter the car).

Add ABS to every older session at once (backfill_abs.bat runs this):
    .venv\\Scripts\\python app/add_gps_from_ibt.py --all laps
"""
from __future__ import annotations

import argparse
import json
import re
from datetime import datetime
from pathlib import Path

import numpy as np
import pandas as pd

TELEMETRY_DIR = Path.home() / "Documents" / "iRacing" / "telemetry"


def read_ibt(path: Path) -> pd.DataFrame:
    import irsdk
    ibt = irsdk.IBT()
    ibt.open(str(path))
    try:
        cols = {"t": "SessionTime", "lat": "Lat", "lon": "Lon", "speed_ms": "Speed", "sess": "SessionNum",
                "abs": "BrakeABSactive"}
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


def _stamp(text: str) -> datetime | None:
    """Date and time in a session folder name (..._2026-12-14_1742) or an .ibt name (... 2026-12-14 17-41-55)."""
    m = re.search(r"(\d{4}-\d{2}-\d{2})[ _](\d{2})-?(\d{2})", text)
    return datetime.strptime(f"{m[1]} {m[2]}{m[3]}", "%Y-%m-%d %H%M") if m else None


def ibts_by_name(session: Path, span_s: float = 0, folder: Path = TELEMETRY_DIR) -> list[Path]:
    """Every .ibt that can belong to the session, oldest first: started from 20 minutes before the
    session folder's time to 30 minutes after its last lap. iRacing starts a new file each time you
    leave and re-enter the car, so one session often has several."""
    when = _stamp(session.name)
    if when is None or not folder.exists():
        return []
    stamped = sorted((s, p) for p in folder.glob("*.ibt") if (s := _stamp(p.name)))
    return [p for s, p in stamped if -20 * 60 <= (s - when).total_seconds() <= span_s + 30 * 60]


def merge(session: Path, ibt_paths: list[Path] | Path | None = None) -> str:
    """Fill GPS and ABS from every given .ibt. Each lap takes them from the file that covers it; a file
    whose speeds don't match a lap leaves that lap alone. A file iRacing still holds open raises
    PermissionError only if laps are missing GPS without it."""
    index = {}
    for listing in ("replay_index.json", "tries.json"):      # laps, and tries between active resets
        p = session / listing
        if p.exists():
            index.update({k: v for k, v in json.loads(p.read_text()).items() if "lap_start_s" in v})
    laps = [n for n in index if (session / f"{n}.csv").exists()]
    if ibt_paths is None:
        starts = [v["lap_start_s"] for v in index.values()]
        ibt_paths = ibts_by_name(session, max(starts) - min(starts) if starts else 0)
        if not ibt_paths and starts and (found := find_ibt(starts)):
            ibt_paths = [found]
    elif isinstance(ibt_paths, Path):
        ibt_paths = [ibt_paths]
    if not ibt_paths:
        return "No matching .ibt found (is iRacing disk telemetry on? Alt+L)."
    done: set[str] = set()
    used, bad, locked, broken, has_abs = [], [], None, [], False
    for p in ibt_paths:
        try:
            ibt = read_ibt(p)
        except PermissionError as e:
            locked = e
            continue
        except Exception:            # an empty or cut-off file never stops the others
            broken.append(p.name)
            continue
        ok, wrong = _merge_one(session, index, ibt)
        if ok:
            used.append(p.name)
            done |= ok
            has_abs = has_abs or "abs" in ibt
        bad += wrong
    if locked is not None and len(done) < len(laps):
        raise locked
    what = "GPS and ABS" if has_abs else "GPS"
    msg = f"{what} added to {len(done)} of {len(laps)} {'laps and tries' if any('_try' in n for n in laps) else 'laps'} from {used[0] if len(used) == 1 else f'{len(used)} telemetry files'}."
    missing = [n for n in laps if n not in done]
    if missing:
        msg += f" CHECK: no matching telemetry for {', '.join(n.rsplit('_', 1)[-1] for n in missing) if len(missing) <= 3 else f'{len(missing)} laps'}"
        msg += " (speeds disagree)." if set(bad) & set(missing) else "."
    if broken:
        msg += f" Could not read {len(broken)} file{'s' if len(broken) > 1 else ''} (empty or cut off)."
    return msg


def _merge_one(session: Path, index: dict, ibt: pd.DataFrame) -> tuple[set[str], list[str]]:
    """Fill the laps this file covers. Returns the laps filled and the laps whose speeds disagree."""
    if "lat" in ibt:
        ibt = ibt[(ibt["lat"] != 0) | (ibt["lon"] != 0)]
    done, wrong = set(), []
    for name, info in index.items():
        f = session / f"{name}.csv"
        if not f.exists():
            continue
        if "sess" in ibt and info.get("session_num") is not None:
            src = ibt[ibt["sess"] == info["session_num"]]
        else:
            src = ibt
        if len(src) < 2:
            continue
        lap = pd.read_csv(f)
        t_abs = info["lap_start_s"] + lap["t"].values
        inside = (t_abs >= src["t"].min()) & (t_abs <= src["t"].max())
        if not inside.any():
            continue
        # sanity check: .ibt speed should match the logged speed at the same moments
        sp = np.interp(t_abs, src["t"].values, src["speed_ms"].values) * 3.6
        if not float(np.nanmedian(np.abs(sp[inside] - lap["speed"].values[inside]))) < 2:   # wrong file: leave this lap as it was
            wrong.append(name)
            continue
        old = lambda c: lap[c].values if c in lap else np.nan      # outside this file: keep what another one gave
        for c in ("lat", "lon"):
            if c in src:
                lap[c] = np.where(inside, np.interp(t_abs, src["t"].values, src[c].values), old(c))
        if "abs" in src:   # on/off: take the nearest sample, never a blend
            k = np.clip(np.searchsorted(src["t"].values, t_abs), 0, len(src) - 1)
            lap["abs"] = np.where(inside, src["abs"].values[k], old("abs"))
        lap.to_csv(f, index=False)
        done.add(name)
    return done, wrong


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("session", type=Path, help="a session folder, or with --all the laps folder")
    ap.add_argument("--ibt", type=Path, nargs="+", help="one or more .ibt files")
    ap.add_argument("--all", action="store_true", help="every session in the folder that has no ABS yet")
    a = ap.parse_args()
    if not a.all:
        print(merge(a.session, a.ibt))
        return
    for s in sorted(p for p in a.session.iterdir() if (p / "replay_index.json").exists()):
        first = next(iter(sorted(s.glob("*_lap*.csv"))), None)
        if first is not None and "abs" in pd.read_csv(first, nrows=1).columns:
            if pd.read_csv(first, usecols=["abs"])["abs"].notna().any():
                print(f"{s.name}: already has ABS")
                continue
        try:
            print(f"{s.name}: {merge(s)}")
        except Exception as e:   # one bad session never stops the rest
            print(f"{s.name}: skipped ({e})")


if __name__ == "__main__":
    main()
