"""Re-check a recorded session folder with the latest rules, without driving again.

    .venv\\Scripts\\python app/repair_old_session.py laps\\session_2026-12-14_1540

Recomputes off-track and incident events from the lap files, and moves iRacing's
official lap times onto the lap they belong to (older logger versions saved them one
lap late). Updates lap_context.json in place; keeps a backup as lap_context.bak.json.
"""

from __future__ import annotations

import json
import shutil
import sys
from pathlib import Path

import pandas as pd

from lap_tools import offtrack_events


def main() -> None:
    if len(sys.argv) != 2:
        raise SystemExit(__doc__)
    folder = Path(sys.argv[1])
    p = folder / "lap_context.json"
    ctx = json.loads(p.read_text())
    shutil.copy(p, folder / "lap_context.bak.json")
    names = sorted(ctx)
    measured = {}
    for k in names:
        f = folder / f"{k}.csv"
        if not f.exists():
            continue
        d = pd.read_csv(f)
        measured[k] = float(d["t"].iloc[-1] - d["t"].iloc[0])
        offs = offtrack_events(d)
        ctx[k].pop("offtracks", None)
        if offs:
            ctx[k]["offtracks"] = offs
    # Official lap times: older versions saved lap N-1's time on lap N. Pick the shift
    # (0 or 1 lap) that best matches the measured times, then apply it.
    off = {k: ctx[k].pop("official_lap_time") for k in names if "official_lap_time" in ctx[k]}
    order = [k for k in names if k in measured]

    def err(shift):
        e = [abs(off[order[i]] - measured[order[i - shift]]) for i in range(shift, len(order)) if order[i] in off]
        return sum(e) / len(e) if e else 9e9

    shift = 0 if err(0) <= err(1) else 1
    for i in range(shift, len(order)):
        if order[i] in off and abs(off[order[i]] - measured[order[i - shift]]) < 0.5:
            ctx[order[i - shift]]["official_lap_time"] = off[order[i]]
    if shift:
        print("Official lap times were one lap late; moved them back.")
    p.write_text(json.dumps(ctx, indent=2))
    n_off = sum(1 for k in ctx if ctx[k].get("offtracks"))
    print(f"Rescanned {len(measured)} laps: {n_off} with off-tracks or incidents. Backup: lap_context.bak.json")
    for k in names:
        for e in ctx[k].get("offtracks", []):
            print(f"  {k}: {e['surface']} at {e['start_m']:.0f} m")


if __name__ == "__main__":
    main()
