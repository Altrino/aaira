"""Draw a lap-comparison picture for one corner run, like Garage 61's trace view.

Stacked panels against distance: speed, throttle, brake, steering, gear, and the
running time gap to the reference. Your run in red, the reference in blue. The
corner being labeled is shaded; the rest of its complex is shown for context.

make_label_sheets.py calls plot_item() for every item in the pilot sheet. You can also
run it by hand:
    python app/plot_run_vs_reference.py laps\\spa_1\\spa_1_lap05.csv laps\\spa_1\\spa_1_lap09.csv 1200 1650 --out t1.png
"""

from __future__ import annotations

import argparse
from pathlib import Path

import matplotlib

matplotlib.use("Agg")   # draw to files, no window
import matplotlib.pyplot as plt
import numpy as np
import pandas as pd

from lap_tools import load_lap, resample_by_distance

RUN, REF = "#d6453d", "#3b6fd8"
PANELS = [("speed", "Speed (km/h)"), ("throttle", "Throttle"), ("brake", "Brake"),
          ("steer", "Steering (deg)"), ("gear", "Gear")]
MARGIN_M = 60   # show a little before and after the complex


def _window(lap: pd.DataFrame, a: float, b: float) -> pd.DataFrame:
    return lap[(lap["dist"] >= a) & (lap["dist"] <= b)]


def plot_item(run: pd.DataFrame, ref: pd.DataFrame, view_start: float, view_end: float,
              corner_start: float, corner_end: float, title: str, path: Path) -> None:
    """run and ref are resampled laps (1 m grid). Positions in meters from the start line."""
    a, b = view_start - MARGIN_M, view_end + MARGIN_M
    r, f = _window(run, a, b), _window(ref, a, b)
    fig, axes = plt.subplots(len(PANELS) + 1, 1, figsize=(9, 10), sharex=True,
                             gridspec_kw={"hspace": 0.08})
    for ax, (col, label) in zip(axes, PANELS):
        if col in f and f[col].notna().any():
            ax.plot(f["dist"], f[col], color=REF, lw=1.2, label="reference")
        if col in r and r[col].notna().any():
            ax.plot(r["dist"], r[col], color=RUN, lw=1.2, label="this run")
        ax.set_ylabel(label, fontsize=8)

    # Time gap: + means this run is behind the reference at that point.
    grid = np.arange(max(r["dist"].min(), f["dist"].min()), min(r["dist"].max(), f["dist"].max()))
    gap = np.interp(grid, r["dist"], r["t"]) - np.interp(grid, f["dist"], f["t"])
    gap -= gap[0]   # zero at the left edge of the view
    axes[-1].plot(grid, gap, color=RUN, lw=1.2)
    axes[-1].axhline(0, color=REF, lw=0.8)
    axes[-1].set_ylabel("Gap (s)", fontsize=8)
    axes[-1].set_xlabel("Distance from start line (m)", fontsize=8)

    for ax in axes:
        ax.axvspan(corner_start, corner_end, color="0.85", zorder=0)
        ax.tick_params(labelsize=7)
        ax.grid(alpha=0.3)
    axes[0].legend(fontsize=7, loc="lower left")
    axes[0].set_title(title, fontsize=10)
    fig.savefig(path, dpi=110, bbox_inches="tight")
    plt.close(fig)


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("run", type=Path)
    ap.add_argument("ref", type=Path)
    ap.add_argument("start_m", type=float)
    ap.add_argument("end_m", type=float)
    ap.add_argument("--out", type=Path, default=Path("compare.png"))
    a = ap.parse_args()
    run, ref = resample_by_distance(load_lap(a.run)), resample_by_distance(load_lap(a.ref))
    plot_item(run, ref, a.start_m, a.end_m, a.start_m, a.end_m, f"{a.run.stem} vs {a.ref.stem}", a.out)
    print(f"Saved {a.out}")


if __name__ == "__main__":
    main()
