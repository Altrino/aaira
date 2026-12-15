"""Help write a track file: plot the fastest lap and suggest corner boundaries.

    python app/suggest_corners.py laps/my_session 

Prints one suggested corner per braking or lift zone, with start and end in
meters. Group them into complexes by hand (a chicane's two corners go in one
complex) and save as tracks/<track>.json, like tracks/example_track.json.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np

from lap_tools import FULL_THROTTLE, PEDAL_ON, lap_time, load_laps, resample_by_distance


def slow_zones(lap, min_len_m: int = 5):
    """Stretches where the driver is braking or not at full throttle."""
    slow = (lap["brake"].values > PEDAL_ON) | (lap["throttle"].values < FULL_THROTTLE)
    zones, start = [], None
    for i, s in enumerate(slow):
        if s and start is None:
            start = i
        if not s and start is not None:
            if i - start >= min_len_m:
                zones.append((start, i))
            start = None
    if start is not None:
        zones.append((start, len(slow) - 1))
    return zones


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("laps", type=Path)
    ap.add_argument("--out", type=Path, help="default: <session>_track_map.png in the session folder")
    args = ap.parse_args()
    args.out = args.out or args.laps / f"{args.laps.resolve().name}_track_map.png"

    laps = {k: resample_by_distance(v) for k, v in load_laps(args.laps).items()}
    best_id = min(laps, key=lambda k: lap_time(laps[k]))
    lap = laps[best_id]
    d = lap["dist"].values

    corners = []
    for n, (a, b) in enumerate(slow_zones(lap), start=1):
        i_min = a + int(np.argmin(lap["speed"].values[a:b + 1]))
        corners.append({
            "name": f"C{n}",
            "start_m": int(max(d[a] - 30, 0)),        # a little before the brake or lift
            "end_m": int(min(d[b] + 20, d[-1])),      # a little after full throttle
            "apex_m": int(d[i_min]),
            "min_kmh": round(float(lap["speed"].values[i_min]), 1),
        })

    print(f"Fastest lap: {best_id} ({lap_time(lap):.3f} s), length {d[-1]:.0f} m\n")
    print("Suggested corners (merge or rename, then group into complexes):")
    print(json.dumps(corners, indent=2))

    fig, ax = plt.subplots(3, 1, figsize=(16, 8), sharex=True)
    ax[0].plot(d, lap["speed"], lw=1)
    ax[0].set_ylabel("km/h")
    ax[1].plot(d, lap["brake"], lw=1, color="tab:red", label="brake")
    ax[1].plot(d, lap["throttle"], lw=1, color="tab:green", label="throttle")
    ax[1].legend(loc="upper right")
    ax[2].plot(d, lap["steer"], lw=1, color="tab:purple")
    ax[2].set_ylabel("steer deg")
    ax[2].set_xlabel("meters from start/finish")
    for c in corners:
        for a in ax:
            a.axvspan(c["start_m"], c["end_m"], color="0.9", zorder=0)
        ax[0].text(c["apex_m"], c["min_kmh"], c["name"], ha="center", va="top", fontsize=8)
    for a in ax:
        a.set_xticks(np.arange(0, d[-1] + 1, 100), minor=True)
        a.grid(True, which="both", alpha=0.3)
    fig.suptitle(f"{best_id}: shaded = suggested corners")
    fig.tight_layout()
    fig.savefig(args.out, dpi=110)
    print(f"\nPlot saved to {args.out}")


if __name__ == "__main__":
    main()
