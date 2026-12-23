"""Official turn names and numbers for a track, as iRacing drivers know them.

Source: Lovely Track Data (https://github.com/Lovely-Sim-Racing/lovely-track-data),
CC BY-NC-SA 4.0 by Lovely Sim Racing. Fetched once per track and cached in
app/tracks/cache. Your own file in app/tracks/turns/<track-id>.json (same format)
wins over the download, e.g. for a track the source doesn't cover yet. If it corrects
numbers already used in sheets, "was" maps each old number to the right one: files made
before the correction are then read with the right numbers and never rewritten for it.

Each turn comes back as {"name", "start_pct", "end_pct"} (a range) or
{"name", "pct"} (one point), as fractions of the lap from the start line.
"""

from __future__ import annotations

import json
import re
import urllib.request
from pathlib import Path

SOURCE = "https://raw.githubusercontent.com/Lovely-Sim-Racing/lovely-track-data/main/data/iracing/{}.json"
HERE = Path(__file__).parent / "tracks"

# Corners are shown by number (Albert: numbers, not names). Where the source only has
# names, these are the turn numbers drivers use for them. A track missing here gets its
# named turns numbered T1, T2... in track order.
NUMBERS = {
    # Lime Rock classic layout, 7 turns (limerock.com turn-by-turn; Wikipedia: chicane at T5)
    "limerock-2019-gp": {"Big Bend": "T1-T2", "Esses": "T3-T4", "Uphill": "T5",
                         "West Bend": "T6", "Diving Turn": "T7"},
}


def track_file_id(track_id: str) -> str:
    """iRacing TrackName 'limerock 2019 gp' -> 'limerock-2019-gp' (also our folder prefix)."""
    return re.sub(r"[^a-z0-9]+", "-", str(track_id).lower()).strip("-")


def track_id_of(folder: Path) -> str:
    """The session's iRacing track: saved by the logger in sectors.json, else the first
    part of a descriptive folder name (limerock-2019-gp_corvette-..._2026-12-14_1824)."""
    p = Path(folder) / "sectors.json"
    if p.exists():
        tid = json.loads(p.read_text()).get("track_id")
        if tid:
            return track_file_id(tid)
    name = Path(folder).resolve().name
    return name.split("_")[0] if "_" in name else ""


def official_turns(track_id: str) -> list[dict]:
    if not track_id:
        return []
    fid = track_file_id(track_id)
    for p in (HERE / "turns" / f"{fid}.json", HERE / "cache" / f"{fid}.json"):
        if p.exists():
            return _numbered(_parse(json.loads(p.read_text())), fid)
    try:
        with urllib.request.urlopen(SOURCE.format(fid), timeout=5) as r:
            data = json.loads(r.read().decode("utf-8"))
    except Exception:
        return []                         # offline or track not covered: corners keep our own count
    (HERE / "cache").mkdir(parents=True, exist_ok=True)
    (HERE / "cache" / f"{fid}.json").write_text(json.dumps(data, indent=1))
    return _numbered(_parse(data), fid)


def _numbered(turns: list[dict], fid: str) -> list[dict]:
    """Show turns as T-numbers; keep the source's name as 'label'."""
    if all(re.fullmatch(r"T\d+(-T\d+)?", t["name"]) for t in turns):
        return turns
    known = NUMBERS.get(fid, {})
    order = sorted(turns, key=lambda t: t.get("start_pct", t.get("pct", 0)))
    for i, t in enumerate(order, 1):
        t["label"] = t["name"]
        t["name"] = known.get(t["name"], f"T{i}")
    return turns


def _parse(data: dict) -> list[dict]:
    out = []
    for t in data.get("turn", []):
        name = str(t.get("name", "")).strip()
        if not name:
            continue
        if re.fullmatch(r"\d+", name):
            name = f"T{name}"
        if "start" in t and "end" in t:
            out.append({"name": name, "start_pct": float(t["start"]), "end_pct": float(t["end"])})
        elif "marker" in t:
            out.append({"name": name, "pct": float(t["marker"])})
    return out


# ---------------------------------------------------------------- files made before a number was corrected

def _was(track_id: str) -> dict:
    p = HERE / "turns" / f"{track_file_id(track_id)}.json"
    return json.loads(p.read_text(encoding="utf-8")).get("was", {}) if p.exists() else {}


def renumber(name: str, was: dict) -> str:
    """'T8-T10' as counted before the correction -> 'T9-T11'."""
    ends = [x for t in str(name).split("-") for x in was.get(t, t).split("-")]
    return ends[0] if ends[0] == ends[-1] else f"{ends[0]}-{ends[-1]}"


def read_corners(path: Path) -> dict:
    """A <session>_corners_<reference>.json, with the track's right turn numbers."""
    out = json.loads(Path(path).read_text(encoding="utf-8"))
    was = {} if out.get("turns_corrected") else _was(Path(path).parent.name.split("_")[0])
    if was:
        for cx in out["complexes"]:
            for c in cx["corners"]:
                c["name"] = renumber(c["name"], was)
        for k in ("spread", "grip_limit_by_corner"):
            out[k] = {renumber(n, was): v for n, v in (out.get(k) or {}).items()}
    return out


def fix_sheet_corners(df, path: Path):
    """A label sheet's corner column with the right turn numbers. item_id keeps the number it was made with
    (labels are filed under it), so reading a sheet twice, or one saved since, gives the same answer."""
    if not {"item_id", "corner"} <= set(df.columns):
        return df
    made_before: dict[tuple, dict] = {}
    for i, item in df["item_id"].items():
        parts = str(item).split("|")
        if len(parts) != 3:
            continue
        session, ref = re.split(r"_(?:lap|try)", parts[0])[0], parts[2]
        if (session, ref) not in made_before:
            was, files = _was(session.split("_")[0]), []
            if was:
                files = sorted((Path(path).parent.parent / session).glob(f"*_corners_{ref}.json"))
            new = files and json.loads(files[0].read_text(encoding="utf-8")).get("turns_corrected")
            made_before[session, ref] = {} if new else was
        if made_before[session, ref]:
            df.at[i, "corner"] = renumber(parts[1], made_before[session, ref])
    return df
