"""Export label sheets for the private remote labeling page.

Builds, for every label sheet the home screen shows, one JSON file per item: the same
data label.bat's screen shows (traces, line map, evidence table). The remote page reads
these files from the project's private files; it never stores copies of them.

    python app/export_remote.py --root . --out <folder>

Writes <folder>/index.json and <folder>/sheets/<sheet key>/<i>.json.
Labels made on the remote page come back with import_remote_labels.py.
"""
from __future__ import annotations

import argparse
import json
import math
import re
import shutil
from datetime import datetime
from pathlib import Path

import pandas as pd

import label_app as L
from golden_examples import golden_items


def sheet_key(rel: str) -> str:
    """A file-safe name for a sheet path (also the sheet's id on the remote page)."""
    return re.sub(r"[^A-Za-z0-9_.-]+", "__", rel)


def config() -> dict:
    return {"labels": L.LABELS, "directions": L.DIRECTIONS, "dir_by_cause": L.DIRECTIONS_BY_CAUSE,
            "rubric": L.RUBRIC_VERSION, "invalid_reasons": L.INVALID_REASONS, "label_cols": L.LABEL_COLS,
            "golden_targets": L.load_targets()["targets"], "coach_scores": L.load_coach_scores()}


def export(root: Path, out: Path) -> dict:
    st = L.State(root.resolve())
    home = st.home()
    if out.exists():
        shutil.rmtree(out)
    (out / "sheets").mkdir(parents=True)
    sheets, skipped = [], []
    for e in home["sheets"]:
        if not e.get("ready"):
            skipped.append(f"{e['sheet']}: needs a rebuild at home first")
            continue
        key = sheet_key(e["sheet"])
        folder = out / "sheets" / key
        folder.mkdir()
        sh = st.sheet(e["sheet"])
        for i in range(e["n"]):
            d = st.item(e["sheet"], i)
            staged = sh.df.iloc[i].get("experiment_cause")
            d["staged_real"] = "" if staged is None or (isinstance(staged, float) and math.isnan(staged)) else str(staged)
            d["info"]["replay"] = ""          # replays stay at home
            (folder / f"{i}.json").write_text(json.dumps(d, default=L._clean, separators=(",", ":")))
        sheets.append({**{k: v for k, v in e.items() if k != "mtime"}, "key": key,
                       "ids": [str(x) for x in sh.df["item_id"]],
                       "status": [sh.is_done(r) for _, r in sh.df.iterrows()],
                       "sizes": [str(x) for x in sh.df.get("size", pd.Series([""] * len(sh.df)))]})
    try:      # golden examples so far: the remote page adds its own on top for the home card
        golden = [{k: g[k] for k in ("item_id", "sheet", "index", "corner", "size", "corner_delta_s", "ideas", "why", "pro")}
                  | {"cause": g["labels"].get("cause_1", ""), "direction": g["labels"].get("direction", "")}
                  for g in golden_items(root.resolve())]
    except Exception:  # noqa: BLE001
        golden = []
    index = {"built_at": datetime.now().isoformat(timespec="seconds"), "rubric": home["rubric"],
             "sheets": sheets, "cfg": config(), "golden": golden,
             "label_days": home.get("label_days", []),
             "next_coach": home.get("next_coach", {}),
             "relabels": home.get("relabels", [])}
    (out / "index.json").write_text(json.dumps(index, default=L._clean, indent=1))
    return {"sheets": len(sheets), "skipped": skipped}


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--root", type=Path, default=Path("."), help="aaira folder (holds laps/ and pilot/)")
    ap.add_argument("--out", type=Path, required=True, help="folder to write the export into (replaced)")
    a = ap.parse_args()
    r = export(a.root, a.out)
    print(f"Exported {r['sheets']} sheet(s) to {a.out}")
    for s in r["skipped"]:
        print("Skipped", s)


if __name__ == "__main__":
    main()
