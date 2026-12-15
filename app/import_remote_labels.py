"""Bring labels made on the private remote page into the local label sheets.

    python app/import_remote_labels.py --root . remote_labels.json

remote_labels.json is a list of {"sheet", "item_id", "labels", "saved_at"} records, read
from the remote page's storage. A label is added only where the local sheet has none for
that item: labels made at home are never overwritten. Where both exist and differ, the
home label stays and the item is listed as a conflict.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path

from excel_sheet import LABEL_COLS, LABELS
from label_app import Sheet


def same(a: dict, b: dict) -> bool:
    keys = [c for c in LABEL_COLS if c != "labeled_on"]
    return all(str(a.get(c, "") or "") == str(b.get(c, "") or "") for c in keys)


def merge(root: Path, records: list[dict]) -> dict:
    added, kept, conflicts, problems = [], 0, [], []
    sheets: dict[str, Sheet] = {}
    root = root.resolve()
    for r in sorted(records, key=lambda r: r.get("saved_at", "")):
        rel, item_id, lab = r.get("sheet", ""), r.get("item_id", ""), dict(r.get("labels") or {})
        p = (root / rel).resolve()
        if root not in p.parents or p.suffix not in (".csv", ".xlsx") or not p.exists():
            problems.append(f"{rel}: sheet not found")
            continue
        sh = sheets.setdefault(rel, Sheet(p))
        rows = sh.df.index[sh.df["item_id"] == item_id]
        if not len(rows):
            problems.append(f"{rel} {item_id}: item not in sheet")
            continue
        if not lab.get("invalid_reason") and lab.get("cause_1") not in LABELS:
            problems.append(f"{rel} {item_id}: no valid cause")
            continue
        row = sh.df.loc[rows[0]]
        if sh.is_done(row):
            if same(sh.labels_of(row), lab):
                kept += 1
            else:
                conflicts.append(f"{Path(rel).name} {item_id}")
            continue
        lab["labeled_on"] = "remote"
        sh.save(item_id, lab)
        if r.get("saved_at"):                      # keep when it was labeled (the blind relabel waits on it)
            sh.saved[item_id]["saved_at"] = str(r["saved_at"])[:19]
            sh._write_backup()
        added.append(f"{Path(rel).name} {item_id}")
    locked = [rel for rel, sh in sheets.items() if sh.pending]
    return {"added": added, "already_there": kept, "conflicts": conflicts, "problems": problems, "locked": locked}


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("labels", type=Path, help="JSON list of remote label records")
    ap.add_argument("--root", type=Path, default=Path("."), help="aaira folder (holds pilot/)")
    a = ap.parse_args()
    r = merge(a.root, json.loads(a.labels.read_text()))
    print(f"Added {len(r['added'])} label(s); {r['already_there']} already there.")
    for k in ("conflicts", "problems", "locked"):
        if r[k]:
            head = {"conflicts": "Differs from your home label (home kept)",
                    "problems": "Skipped", "locked": "Sheet open in Excel; saved to its backup file"}[k]
            print(f"{head}:\n  " + "\n  ".join(r[k]))


if __name__ == "__main__":
    main()
