"""How often two labelings agree on cause_1: you vs. your blind relabel, or you vs. an expert.

    python app/label_agreement.py pilot/<session>_label_30_best_lap.csv pilot/<session>_label_30_best_lap_blind_relabel.csv

Prints:
  - percent agreement, with a 95% Wilson interval (honest for small samples)
  - Cohen's kappa: agreement after removing what chance alone would give.
    McHugh (2012) treats kappa under 0.60 as inadequate.
  - a confusion table, to see which labels get swapped
This number is the ceiling: the model can't be scored more precisely than you agree with yourself.
"""

from __future__ import annotations

import argparse
import math
from pathlib import Path

import pandas as pd

from excel_sheet import read_sheet


def wilson(k: int, n: int, z: float = 1.96) -> tuple[float, float]:
    if n == 0:
        return (math.nan, math.nan)
    p = k / n
    den = 1 + z * z / n
    mid = (p + z * z / (2 * n)) / den
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / den
    return (mid - half, mid + half)


def cohen_kappa(a: pd.Series, b: pd.Series) -> float:
    n = len(a)
    po = (a == b).mean()
    labels = set(a) | set(b)
    pe = sum((a == l).mean() * (b == l).mean() for l in labels)
    return (po - pe) / (1 - pe) if pe < 1 else 1.0


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("first", type=Path)
    ap.add_argument("second", type=Path)
    ap.add_argument("--column", default="cause_1")
    args = ap.parse_args()

    a = read_sheet(args.first)[["item_id", args.column]].dropna()
    b = read_sheet(args.second)[["item_id", args.column]].dropna()
    m = a.merge(b, on="item_id", suffixes=("_1", "_2"))
    if m.empty:
        raise SystemExit("No item_ids labeled in both files.")
    x, y = m[f"{args.column}_1"], m[f"{args.column}_2"]
    k, n = int((x == y).sum()), len(m)
    lo, hi = wilson(k, n)
    print(f"Items labeled in both: {n}")
    print(f"Agreement: {k}/{n} = {k / n:.0%}  (95% interval {lo:.0%} to {hi:.0%})")
    print(f"Cohen's kappa: {cohen_kappa(x, y):.2f}")
    print("\nConfusion (rows: first file, columns: second file):")
    print(pd.crosstab(x, y).to_string())
    diff = m[x != y]
    if not diff.empty:
        print("\nDisagreements:")
        print(diff.to_string(index=False))


if __name__ == "__main__":
    main()
