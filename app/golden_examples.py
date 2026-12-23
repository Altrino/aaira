"""Golden examples: the labeled items you marked as high-quality examples for the prompt.

    .venv\\Scripts\\python app\\golden_examples.py

Reads every first-pass label sheet under pilot\\ (blind relabels and third reviews are
skipped: golden is marked on the first pass), and writes pilot\\golden_examples.json:
each golden item with its labels, the Driving Ethos ideas it shows, your reason, and the
evidence the sheet measured. Items against a pro's lap count too (Albert, Dec 22); they carry
"reference" = who, and for a lap read from video which differences its error could explain. Prints how many examples each idea has against its target
(golden_targets.json).

Golden items go into the prompt as examples, so they must never be scored as test items:
whatever builds the test set must drop the runs in golden_examples.json (golden_runs(): the
same lap and corner can sit in two sheets, one against your own best and one against a pro).
"""

from __future__ import annotations

import json
import math
import sys
from pathlib import Path

APP = Path(__file__).resolve().parent
sys.path.insert(0, str(APP))
from excel_sheet import LABEL_COLS, read_sheet  # noqa: E402
from lap_tools import TOO_CLOSE_X, line_feature_errors, time_error  # noqa: E402
from track_turns import read_corners  # noqa: E402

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
        out.append(p)
    return out


def _clean(v):
    if v is None or (isinstance(v, float) and math.isnan(v)):
        return ""
    return v


def pro_reference(root: Path, row, evidence: dict) -> tuple[dict, dict]:
    """Who a pro item is compared with, and its evidence without the numbers a video can't show.
    "uncertain" = the differences that are within the video's own error, so the prompt won't lean on them."""
    folder = str(row["lap"]).rsplit("_lap", 1)[0]
    cf = next(iter(sorted((root / "pilot" / folder).glob("*_corners_external.json"))), None)
    corners = read_corners(cf) if cf else {}
    src = corners.get("ref_source") or {}
    ref = {"driver": "pro", "name": src.get("name", ""), "source": src.get("source", "telemetry")}
    if ref["source"] != "video":
        return ref, evidence
    blind = set(src.get("not_measured") or [])
    evidence = {k: v for k, v in evidence.items() if k.split("_", 1)[1] not in blind}
    errors = dict(src.get("error") or {})
    span = next((c for cx in corners.get("complexes", []) for c in cx["corners"] if c["name"] == row.get("corner")), None)
    if span:
        errors.update(line_feature_errors(src, span["start_m"], span["end_m"], evidence.get("ref_apex_m")))
    ref["time_range_s"] = round(TOO_CLOSE_X * time_error(src), 3)
    ref["uncertain"] = sorted(k for k, e in errors.items() if e and isinstance(evidence.get(f"d_{k}"), (int, float))
                              and abs(evidence[f"d_{k}"]) <= TOO_CLOSE_X * e)
    if abs(float(_clean(row.get("corner_delta_s")) or 0)) <= ref["time_range_s"]:
        ref["uncertain"].insert(0, "corner_delta_s")
    return ref, evidence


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
            ref = {}
            if is_pro_sheet(p):
                ref, evidence = pro_reference(root, row, evidence)
            items.append({
                "item_id": row["item_id"], "sheet": p.relative_to(root).as_posix(), "index": index,
                "corner": row.get("corner"), "size": _clean(row.get("size", "")),
                "corner_delta_s": _clean(row.get("corner_delta_s", "")),
                "ideas": [x for x in lab.get("golden_ideas", "").split(",") if x],
                "why": lab.get("golden_why", ""),
                "labels": {k: lab[k] for k in ("cause_1", "direction", "cause_2", "evidence", "notes") if lab.get(k)},
                "evidence": evidence, "pro": bool(ref), **({"reference": ref} if ref else {}),
            })
    return items


def run_of(item_id: str) -> str:
    """'<lap>|<corner>' of an item, whatever it was compared with."""
    return str(item_id).rsplit("|", 1)[0]


def golden_runs(root: Path) -> set[str]:
    """Runs that are prompt examples: leave them out of any test set, in every sheet they appear in."""
    return {run_of(g["item_id"]) for g in golden_items(root)}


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
