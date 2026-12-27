"""Pilot pass/fail: are the labels trustworthy enough to build on?

    python app/pilot_pass_fail.py pilot\\<session>_label_30_best_lap.csv pilot\\<session>_label_30_best_lap_blind_relabel.csv

Checks (targets in checklist.json under "pilot"):
  1. Real cause: rows NOT labeled insufficient_evidence.
  2. Self-agreement: blind relabel matches cause_1. This is the trust check. Until it
     passes, don't tune any prompt: you'd be fitting your own inconsistency. Tiny losses
     (smaller than the corner's normal spread, gate_s) are scored on their own line and don't
     count toward the bar (Albert, Dec 26).
  3. Video: rows that needed the replay (the model can't see those).
Each line shows the count, a 95% range, and PASS or FAIL. On FAIL it says what to fix.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pandas as pd

from label_agreement import wilson
from excel_sheet import read_sheet

DEFAULTS = {"real_cause_min": 24, "self_agree_min": 24, "needed_video_max": 6, "trusted_agree_min": 27}


def is_tiny(items: pd.DataFrame) -> pd.Series:
    """Losses to the reference smaller than the corner's normal lap-to-lap spread. Sheets without those columns: none."""
    if not {"corner_delta_s", "gate_s"} <= set(items.columns):
        return pd.Series(False, index=items.index)
    return pd.to_numeric(items["corner_delta_s"], errors="coerce") <= pd.to_numeric(items["gate_s"], errors="coerce")


def main() -> None:
    if len(sys.argv) != 3:
        raise SystemExit(__doc__)
    first, second = read_sheet(Path(sys.argv[1])), read_sheet(Path(sys.argv[2]))
    cfg = Path(__file__).parent / "checklist.json"
    t = {**DEFAULTS, **(json.loads(cfg.read_text()).get("pilot", {}) if cfg.exists() else {})}
    if "invalid_reason" in first:
        bad = first["invalid_reason"].fillna("").astype(str).str.split(":").str[0].str.strip()
        bad = bad[bad != ""]
        if len(bad):
            why = ", ".join(f"{r} {k}" for r, k in bad.value_counts().items())
            print(f"Left out {len(bad)} invalid items ({why}).")
    first = first[first["cause_1"].notna()]
    n = len(first)
    scale = n / 30 if n else 1        # targets are written for 30 rows

    real = int((first["cause_1"] != "insufficient_evidence").sum())
    video = int((first.get("needed_video", "") == "yes").sum())
    both = first.merge(second[["item_id", "cause_1"]], on="item_id", suffixes=("", "_2")).dropna(subset=["cause_1_2"])
    tiny = is_tiny(both)
    small, both = both[tiny], both[~tiny]
    agree = int((both["cause_1"] == both["cause_1_2"]).sum())

    rows = [
        ("Real cause", real, n, real >= t["real_cause_min"] * scale,
         "Evidence is missing from the inputs, or the rubric is unclear. Read the insufficient_evidence rows."),
        ("Self-agreement", agree, len(both), len(both) > 0 and agree >= t["self_agree_min"] * len(both) / 30,
         "Labels are shaky. Fix the rubric where you disagreed with yourself, then relabel. No prompt tuning yet."),
        ("Needed video", video, n, video <= t["needed_video_max"] * scale,
         "The model can't see what you used. Note which input was missing; add it or drop that label."),
    ]
    ok_all = True
    for name, k, total, ok, fix in rows:
        lo, hi = wilson(k, total) if total else (0, 0)
        lo, hi = max(lo, 0.0), min(hi, 1.0)
        print(f"{'PASS' if ok else 'FAIL'}  {name}: {k}/{total}  (95% range {lo:.0%} to {hi:.0%})")
        if not ok:
            print(f"      Fix: {fix}")
        ok_all &= ok
        if name == "Self-agreement" and len(small):
            print(f"      Tiny losses, scored apart: {int((small['cause_1'] == small['cause_1_2']).sum())}/{len(small)}. "
                  "They don't count toward the bar.")
    trusted = len(both) > 0 and agree >= t["trusted_agree_min"] * len(both) / 30
    print(f"{'YES ' if trusted else 'NOT YET'}  Trusted labels (about 90% self-agreement): prompt tuning "
          f"{'allowed' if trusted else 'not allowed until a fresh blind relabel reaches it'}.")
    print("\nPilot PASSED: go to Phase 3." if ok_all else "\nPilot not passed: fix the FAIL lines, then run a short pilot again.")


if __name__ == "__main__":
    main()
