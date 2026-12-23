"""The Examples tab: the shortlisted AI Coach examples, for you to keep or reject.

The shortlist is example_tiers.json. Your choices are saved in pilot\\example_picks.json, next to
your sheets, so they stay on your PC. Nothing here changes a label or the coach's prompt.
"""
from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path

TIERS = Path(__file__).resolve().parent / "example_tiers.json"
PICKS = ("keep", "reject", "")          # "" = undecided again


def load_tiers() -> dict:
    return json.loads(TIERS.read_text(encoding="utf-8"))


def picks_path(root: Path) -> Path:
    return root / "pilot" / "example_picks.json"


def load_picks(root: Path) -> dict:
    p = picks_path(root)
    return json.loads(p.read_text(encoding="utf-8")) if p.exists() else {}


def save_pick(root: Path, item_id: str, pick: str, reason: str = "") -> dict:
    if item_id not in {e["item_id"] for e in load_tiers()["examples"]}:
        raise ValueError("That corner isn't on the shortlist.")
    if pick not in PICKS:
        raise ValueError("Pick keep or reject.")
    picks = load_picks(root)
    if pick or reason.strip():          # a comment alone is kept too
        picks[item_id] = {"pick": pick, "reason": reason.strip(), "saved_at": datetime.now().isoformat(timespec="seconds")}
    else:
        picks.pop(item_id, None)
    p = picks_path(root)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(picks, indent=1, ensure_ascii=False), encoding="utf-8")
    tmp.replace(p)
    return picks.get(item_id, {})
