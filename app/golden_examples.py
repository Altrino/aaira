"""Golden examples: the labeled items you marked as high-quality examples for the prompt.

    .venv\\Scripts\\python app\\golden_examples.py

Reads every first-pass label sheet under pilot\\ (blind relabels and third reviews are
skipped: golden is marked on the first pass), and writes pilot\\golden_examples.json:
each golden item with its labels, the Driving Ethos ideas it shows, your reason, and the
evidence the sheet measured. Prints how many examples each idea has against its target
(golden_targets.json).

Golden items go into the prompt as examples, so they must never be scored as test items:
whatever builds the test set must drop the item_ids in golden_examples.json (golden_ids()).
"""

from __future__ import annotations

import json
import math
import sys
from pathlib import Path

APP = Path(__file__).resolve().parent
sys.path.insert(0, str(APP))
from excel_sheet import LABEL_COLS, read_sheet  # noqa: E402

TARGETS = APP / "golden_targets.json"


def load_targets() -> dict:
    return json.loads(TARGETS.read_text(encoding="utf-8"))


def is_pro_sheet(p: Path) -> bool:
    """A sheet (any round) whose reference is another driver's lap: <session>_label_<n>_external..."""
    return "_external" in p.stem.rsplit("_label_", 1)[-1]


def first_pass_sheets(root: Path) -> list[Path]:
    out = []
    for p in sorted([*(root / "pilot").glob("*/*_label_*.csv"), *(root / "pilot").glob("*/*_label_*.xlsx")]):
        if p.name.startswith("~$") or p.stem.endswith(("_blind_relabel", "_third_review")):
            continue
        if is_pro_sheet(p):      # labels against another driver stay apart from the ones vs his own best
            continue
        out.append(p)
    return out


def _clean(v):
    if v is None or (isinstance(v, float) and math.isnan(v)):
        return ""
    return v


def golden_items(root: Path) -> list[dict]:
    """Every item marked golden, newest label wins (the sheet, or its .labels.json backup when
    the sheet was locked)."""
    items = []
    for p in first_pass_sheets(root):
        try:
            df = read_sheet(p)
        except Exception:  # noqa: BLE001
            continue
        backup = p.with_suffix(".labels.json")
        saved = json.loads(backup.read_text()) if backup.exists() else {}
        for index, (_, row) in enumerate(df.iterrows()):
            lab = {c: str(_clean(row.get(c, ""))) for c in LABEL_COLS}
            lab.update({k: v for k, v in saved.get(row["item_id"], {}).items() if k in LABEL_COLS})
            if lab.get("golden") != "yes" or not lab.get("cause_1"):
                continue
            evidence = {k: _clean(v) for k, v in row.items()
                        if k.startswith(("d_", "run_", "ref_", "gap_")) and _clean(v) != ""}
            items.append({
                "item_id": row["item_id"], "sheet": p.relative_to(root).as_posix(), "index": index,
                "corner": row.get("corner"), "size": _clean(row.get("size", "")),
                "corner_delta_s": _clean(row.get("corner_delta_s", "")),
                "ideas": [x for x in lab.get("golden_ideas", "").split(",") if x],
                "why": lab.get("golden_why", ""),
                "labels": {k: lab[k] for k in ("cause_1", "direction", "cause_2", "evidence", "notes") if lab.get(k)},
                "evidence": evidence,
            })
    return items


def golden_ids(root: Path) -> set[str]:
    """item_ids that are prompt examples: leave these out of any test set."""
    return {g["item_id"] for g in golden_items(root)}


def coverage(items: list[dict], targets: dict | None = None) -> list[dict]:
    """Per Ethos idea: how many golden examples you have, and how many it wants."""
    targets = targets or load_targets()
    want = targets.get("want_default", 2)
    return [{**t, "want": t.get("want", want), "have": sum(t["id"] in g["ideas"] for g in items)}
            for t in targets["targets"]]


def main() -> None:
    root = APP.parent
    items = golden_items(root)
    out = root / "pilot" / "golden_examples.json"
    out.parent.mkdir(exist_ok=True)
    out.write_text(json.dumps(items, indent=2, default=str), encoding="utf-8")
    print(f"{len(items)} golden examples -> {out}")
    for c in coverage(items):
        print(f"  {c['have']}/{c['want']}  {c['idea']}")


if __name__ == "__main__":
    main()
