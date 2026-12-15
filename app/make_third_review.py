"""Make a third review sheet: only the items where your blind relabel disagreed with your
first pass, shuffled, labels removed.

    python app/make_third_review.py pilot/<session>/<sheet>.csv

Label it blind, like the relabel. final_labels.py then takes 2 of 3 as the final label.
Your self-agreement score still comes from rounds 1 and 2 only (pilot_pass_fail.py).
"""
from __future__ import annotations

import argparse
from pathlib import Path

import pandas as pd

from excel_sheet import LABEL_COLS, read_sheet, write_sheet


def answer(df: pd.DataFrame) -> pd.Series:
    """What each item was labeled: its cause, or 'invalid' (blank if not labeled)."""
    cause = df["cause_1"].fillna("").astype(str) if "cause_1" in df else pd.Series("", index=df.index)
    inv = df["invalid_reason"].fillna("").astype(str) if "invalid_reason" in df else pd.Series("", index=df.index)
    return cause.where(cause != "", inv.map(lambda x: "invalid" if x else ""))


def disagreements(first: pd.DataFrame, blind: pd.DataFrame) -> pd.DataFrame:
    """Rows of the first sheet whose round-2 answer differs from round 1 (both labeled)."""
    a = first.assign(_r1=answer(first))
    b = blind.assign(_r2=answer(blind))[["item_id", "_r2"]]
    both = a.merge(b, on="item_id")
    both = both[(both["_r1"] != "") & (both["_r2"] != "")]
    return both[both["_r1"] != both["_r2"]].drop(columns=["_r1", "_r2"])


def third_of(first: Path) -> Path:
    return first.with_name(first.stem + "_third_review.csv")      # always CSV


def blind_of(first: Path) -> Path:
    return first.with_name(first.stem + "_blind_relabel" + first.suffix)


def make(first_path: Path, out: Path | None = None, seed: int = 23) -> str:
    out = out or third_of(first_path)
    if out.exists():
        return "Third review sheet already exists."
    blind_path = blind_of(first_path)
    if not blind_path.exists():
        return "Make and label the blind relabel first."
    first, blind = read_sheet(first_path), read_sheet(blind_path)
    if (answer(blind) == "").any():
        return "Finish the blind relabel first."
    diff = disagreements(first, blind)
    if diff.empty:
        return "You agreed with yourself on every item: no third review needed."
    sub = diff.sample(frac=1, random_state=seed).drop(columns=LABEL_COLS, errors="ignore")
    write_sheet(sub, out)
    return f"Wrote {len(sub)} items you disagreed on to {out.name}. Label them blind, like the relabel."


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("first", type=Path, help="the first-pass label sheet")
    ap.add_argument("--out", type=Path)
    a = ap.parse_args()
    print(make(a.first, a.out))


if __name__ == "__main__":
    main()
