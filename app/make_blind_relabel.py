"""Make a blind relabel sheet: a shuffled subset of items you already labeled, labels removed.

    python app/make_blind_relabel.py pilot/<session>/<session>_label_30_best_lap.csv

Do this a few days after the first pass, without looking at your first labels.
Then compare with label_agreement.py.
"""

from __future__ import annotations

import argparse
from pathlib import Path

from excel_sheet import LABEL_COLS, read_sheet, write_sheet


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("labeled", type=Path)
    ap.add_argument("--n", type=int, default=30)
    ap.add_argument("--seed", type=int, default=11)
    ap.add_argument("--out", type=Path, help="default: next to the labeled sheet, named ..._blind_relabel.csv")
    args = ap.parse_args()
    args.out = args.out or args.labeled.with_name(args.labeled.stem + "_blind_relabel" + args.labeled.suffix)

    df = read_sheet(args.labeled)
    df = df[df["cause_1"].notna()]
    if df.empty:
        raise SystemExit("No labeled rows yet: fill cause_1 in the first sheet before making the relabel sheet.")
    spread = None
    if args.labeled.suffix == ".xlsx":   # older Excel sheets: keep the spread tab
        try:
            import pandas as pd
            spread = pd.read_excel(args.labeled, sheet_name="spread", header=1)
        except Exception:
            spread = None
    sub = df.sample(n=min(args.n, len(df)), random_state=args.seed).drop(columns=LABEL_COLS, errors="ignore")
    write_sheet(sub, args.out, spread)
    print(f"Wrote {len(sub)} items to {args.out}")


if __name__ == "__main__":
    main()
