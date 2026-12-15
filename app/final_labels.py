"""Final label per item from up to three blind rounds: first pass, blind relabel, third review.

    python app/final_labels.py pilot/<session>/<sheet>.csv

- Rounds 1 and 2 agree: that is the final label.
- They disagree: the third review breaks the tie when it matches one of them (2 of 3).
- All three differ: "unclear". Those items point at the rubric, not at the labeler.
Writes <sheet>_final.csv next to the sheet. Agreement scores still come from rounds 1 and 2
only (pilot_pass_fail.py), so the third round never inflates them.
"""
from __future__ import annotations

import argparse
from pathlib import Path

import pandas as pd

from excel_sheet import read_sheet
from make_third_review import answer, blind_of, third_of

KEEP = ["cause_1", "direction", "cause_2", "invalid_reason"]


def rounds(first_path: Path) -> list[pd.DataFrame]:
    out = [read_sheet(first_path)]
    for p in (blind_of(first_path), third_of(first_path)):
        out.append(read_sheet(p) if p.exists() else pd.DataFrame(columns=["item_id", *KEEP]))
    return out


def final(first_path: Path) -> pd.DataFrame:
    r = rounds(first_path)
    ans = [df.assign(_a=answer(df)).set_index("item_id") for df in r]
    rows = []
    for item in ans[0].index:
        a = [d.at[item, "_a"] if item in d.index else "" for d in ans]
        if a[0] and a[1] and a[0] == a[1]:
            pick, status = 0, "agreed"
        elif a[0] and a[1] and a[2]:
            pick = 0 if a[2] == a[0] else 1 if a[2] == a[1] else None
            status = "2 of 3" if pick is not None else "unclear"
        elif a[0] and a[1]:
            pick, status = None, "needs third review"
        elif a[0] and item not in ans[1].index:
            pick, status = 0, "first pass only"
        else:
            pick, status = None, "not labeled yet"
        src = ans[pick].loc[item] if pick is not None else None
        row = {"item_id": item, "status": status, "round_1": a[0], "round_2": a[1], "round_3": a[2]}
        for c in KEEP:
            v = src.get(c) if src is not None else ""
            row[f"final_{c}"] = "" if v is None or (isinstance(v, float) and pd.isna(v)) else v
        rows.append(row)
    return pd.DataFrame(rows)


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("first", type=Path, help="the first-pass label sheet")
    a = ap.parse_args()
    df = final(a.first)
    out = a.first.with_name(a.first.stem + "_final.csv")
    df.to_csv(out, index=False)
    print("Final labels: " + ", ".join(f"{k} {v}" for k, v in df["status"].value_counts().items()))
    print(f"Wrote {out.name}")


if __name__ == "__main__":
    main()
