"""Official turn names and numbers for a track, as iRacing drivers know them.

Source: Lovely Track Data (https://github.com/Lovely-Sim-Racing/lovely-track-data),
CC BY-NC-SA 4.0 by Lovely Sim Racing. Fetched once per track and cached in
app/tracks/cache. Your own file in app/tracks/turns/<track-id>.json (same format)
wins over the download, e.g. for a track the source doesn't cover yet. If it corrects
numbers already used in sheets, "was" maps each old number to the right one: files made
before the correction are then read with the right numbers and never rewritten for it.
"since" marks a list added after sheets were made on that track: without "was", those
sheets keep the numbers they have and only new sessions use the list (Albert, Dec 23).

A download is only trusted if it passes numbers_ok. To confirm a track for good, check its
turns once against an official map and save them as a file in app/tracks/turns.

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
# names, these are the turn numbers drivers use for them.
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


def official_turns(track_id: str, num_turns: int | None = None, as_before: bool = False) -> tuple[list[dict], bool]:
    """(turns, confirmed). Confirmed = the numbers can be trusted: a list we checked by hand, or a download
    that passes numbers_ok. Otherwise turns are counted in track order and every screen says so.
    num_turns: how many turns iRacing says the track has. as_before: the numbers sheets had before Dec 23,
    to rebuild one of those without renaming its corners."""
    if not track_id:
        return [], False
    fid = track_file_id(track_id)
    own = _read(HERE / "turns" / f"{fid}.json")
    if own and not (as_before and own.get("since")):
        return _parse(own), own.get("confirmed", True)
    data = _read(HERE / "cache" / f"{fid}.json") or _download(fid)
    turns = sorted(_parse(data or {}), key=_at)
    if not as_before and fid not in NUMBERS:
        for numbered in (real_numbers(turns), listed_numbers(data or {})):
            if numbered and numbers_ok(numbered, num_turns):
                return numbered, True
    return _counted(turns, fid), fid in NUMBERS


def _read(p: Path) -> dict | None:
    return json.loads(p.read_text(encoding="utf-8")) if p.exists() else None


def _download(fid: str) -> dict | None:
    try:
        with urllib.request.urlopen(SOURCE.format(fid), timeout=5) as r:
            data = json.loads(r.read().decode("utf-8"))
    except Exception:
        return None                       # offline or track not covered: corners keep our own count
    (HERE / "cache").mkdir(parents=True, exist_ok=True)
    (HERE / "cache" / f"{fid}.json").write_text(json.dumps(data, indent=1))
    return data


def _at(t: dict) -> float:
    return t.get("start_pct", t.get("pct", 0))


def real_numbers(turns: list[dict]) -> list[dict] | None:
    """The turns under the numbers the source gives them ('Turn 8' or 'T8' -> T8), or None if any has only a
    name: a name says nothing about how many numbers it covers (Road America's Carousel is T9 and T10)."""
    out = []
    for t in turns:
        m = re.fullmatch(r"(?:T|Turns? ?)(\d+)(?:-T?(\d+))?", t["name"], re.IGNORECASE)
        if not m:
            return None
        out.append({**t, "label": t["name"], "name": f"T{m[1]}" + (f"-T{m[2]}" if m[2] else "")})
    return out or None


def listed_numbers(data: dict) -> list[dict] | None:
    """The turns under the source's separate "number" field, which some tracks (Miami) have instead of a
    name or next to one; or None if any turn lacks it. Placed by their one point, like our own checked lists:
    a range would cut a corner inside a braking zone, and corners run brake to brake."""
    turns = data.get("turn", [])
    if not turns or not all(isinstance(t.get("number"), int) and "marker" in t for t in turns):
        return None
    return sorted(_parse({"turn": [{"name": f"T{t['number']}", "marker": t["marker"]} for t in turns]}), key=_at)


def numbers_ok(turns: list[dict], num_turns: int | None) -> bool:
    """T1, T2, T3... in track order with none missing, ending at the number of turns iRacing reports."""
    seen: list[int] = []
    for t in turns:
        ends = [int(x) for x in re.findall(r"\d+", t["name"])]
        seen += range(ends[0], ends[-1] + 1)
    return bool(num_turns) and seen == list(range(1, int(num_turns) + 1))


def _counted(turns: list[dict], fid: str) -> list[dict]:
    """Turns numbered in track order; the source's name is kept as 'label'."""
    if all(re.fullmatch(r"T\d+(-T\d+)?", t["name"]) for t in turns):
        return turns
    known = NUMBERS.get(fid, {})
    return [{**t, "label": t["name"], "name": known.get(t["name"], f"T{i}")} for i, t in enumerate(turns, 1)]


def display_names(folder: Path, corners: list[dict], length_m: float) -> tuple[list[str], bool]:
    """(names, confirmed) for a new session that borrows its corners from an older one on the same track:
    the older session keeps the numbers it was made with, the new one shows the checked ones."""
    tid, names = track_id_of(folder), [c["name"] for c in corners]
    fid = track_file_id(tid) if tid else ""
    own = (_read(HERE / "turns" / f"{fid}.json") or {}) if fid else {}
    if own.get("since"):
        names = [turns_in(tid, c["start_m"], c["end_m"], length_m) or c["name"] for c in corners]
    return names, own.get("confirmed", True) if own else fid in NUMBERS


def turns_in(track_id: str, start_m: float, end_m: float, length_m: float) -> str:
    """The checked numbers of the turns between two points ('T10-T12'); '' without a checked list."""
    own = _read(HERE / "turns" / f"{track_file_id(track_id)}.json")
    mid = lambda t: (t["start_pct"] + t["end_pct"]) / 2 if "start_pct" in t else t["pct"]
    names = [x for t in sorted(_parse(own or {}), key=_at) if start_m <= mid(t) * length_m < end_m for x in t["name"].split("-")]
    return "" if not names else names[0] if len(set(names)) == 1 else f"{names[0]}-{names[-1]}"


def iracing_turns(folder: Path) -> int | None:
    """How many turns iRacing says the track has, saved by the logger since Dec 23 (so also: is this a new session)."""
    return (_read(Path(folder) / "sectors.json") or {}).get("num_turns")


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
