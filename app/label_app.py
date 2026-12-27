"""The labeling screen: label corner runs one at a time in your browser.

    .venv\\Scripts\\python app\\label_app.py          (or double-click label.bat)

Opens http://localhost:8765. The home page lists every label sheet in pilot\\.
Each item shows your traces against the reference, the track map, which inputs
differ more than usual, and the label form. Labels are saved into the sheet's
label columns (and into a backup file next to it, <sheet>.labels.json, so nothing
is lost if the sheet is open in Excel). Only this PC can open the page.
"""

from __future__ import annotations

import argparse
import json
import math
import subprocess
import sys
import threading
import webbrowser
from datetime import datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import numpy as np
import pandas as pd

APP = Path(__file__).resolve().parent
sys.path.insert(0, str(APP))

import example_review as er  # noqa: E402
from golden_examples import coverage, golden_items, golden_runs, is_pro_sheet, load_targets, run_of  # noqa: E402


def load_coach_scores() -> dict:
    """AI Coach results per version (app/coach_scores.json), for the home page's progress chart."""
    f = Path(__file__).resolve().parent / "coach_scores.json"
    return json.loads(f.read_text(encoding="utf-8")) if f.exists() else {"versions": []}
from excel_sheet import DIRECTIONS, DIRECTIONS_BY_CAUSE, INVALID_REASONS, LABEL_COLS, LABELS, RUBRIC_VERSION, read_sheet  # noqa: E402
import case_study as cs  # noqa: E402
import driver_profile as dp  # noqa: E402
import line_study as ls  # noqa: E402
from track_turns import display_names, iracing_turns, read_corners  # noqa: E402
from pilot_pass_fail import is_tiny  # noqa: E402
from make_third_review import disagreements, make as make_third, third_of  # noqa: E402
from lap_tools import lift_input, LINE_ROUGH_M, TOO_CLOSE_X, bend_side, lap_source, line_error, line_feature_errors, video_score, normal_spread, variance_settings, FULL_THROTTLE, PEDAL_ON, corner_features, load_lap, resample_by_distance, segment, segment_time, time_error  # noqa: E402

PORT = 8765
MARGIN_M = 60          # traces show a little before and after the complex
TURN_IN_SMOOTH = 5     # smoothing for turn-in (samples, about 1 m each)
TURN_IN_MIN_DEG = 10   # a corner needs at least this much steering to have a turn-in
PHASE_MIN_M = 10       # a corner phase shorter than this is merged into the next
STEP_M = 2             # trace resolution sent to the page (meters)
RELABEL_WAIT_DAYS = 3
CURRENT_REFERENCE = "corner_best"   # make_label_sheets.py's default; sheets built another way are "old setup"  # blind relabel works best a few days after the first pass

# Plain names for the input features, in the order a driver meets them.
FEATURES = {
    "brake_on_m": ("Brake point", "m"), "peak_brake": ("Peak brake", ""), "brake_build_m": ("Brake build", "m"),
    "brake_release_m": ("Trail release length", "m"), "brake_off_m": ("Brake fully off", "m"),
    "entry_kmh": ("Entry speed", "km/h"), "min_kmh": ("Min speed", "km/h"), "apex_m": ("Slowest point", "m"),
    "steer_peak_deg": ("Peak steering", "deg"), "steer_per_g_apex": ("Steering per g at slowest point", "deg/g"),
    "steer_corrections": ("Steering corrections", ""), "yaw_peak_dps": ("Peak yaw rate", "deg/s"),
    "peak_lat_g": ("Peak lateral g", "g"), "coast_m": ("Coasting", "m"), "lift_m": ("Lift length", "m"),
    "min_throttle": ("Lowest throttle", ""), "throttle_on_m": ("Throttle pickup", "m"),
    "full_throttle_m": ("Full throttle", "m"), "throttle_lift": ("Lift after pickup", ""),
    "gear_apex": ("Gear at slowest point", ""), "upshift_m": ("First upshift", "m"), "exit_kmh": ("Exit speed", "km/h"),
    "line_entry_m": ("Line at entry", "m"), "line_apex_m": ("Line at slowest point", "m"),
    "line_exit_m": ("Line at exit", "m"), "line_max_m": ("Biggest line gap", "m"),
    # extra evidence, from what Albert wrote in his first labels (speed at the brake point,
    # lifting early, scrubbing speed, throttle use and how fast it reaches 100%)
    "throttle_off_m": ("Off throttle", "m"), "lift_to_brake_m": ("Lift before braking", "m"), "speed_at_ref_brake_kmh": ("Speed at ref's brake point", "km/h"),
    "speed_lost_kmh": ("Speed scrubbed", "km/h"), "throttle_after_apex": ("Throttle used after slowest point", "%"),
    "pickup_to_full_m": ("Pickup to full throttle", "m"), "turn_in_m": ("Turn-in", "m"),
    "steer_unwind_m": ("Steering unwind", "m"), "round_pct": ("Roundness", "%"), "tight_m": ("Smallest radius", "m"),
    # grip use: share of the most grip this car showed in this corner at that speed and direction (lap_tools.grip_limit)
    "grip_entry_pct": ("Grip used, entry", "%"), "grip_exit_pct": ("Grip used, exit", "%"),
    "grip_low_pct": ("Grip used, weakest 20 m", "%"),
}

# How a difference reads in words: (when you are higher, when you are lower). {a} = size.
PHRASES = {
    "brake_on_m": ("braked {a} m later", "braked {a} m earlier"),
    "peak_brake": ("{a}% more peak brake", "{a}% less peak brake"),
    "brake_build_m": ("took {a} m longer to reach peak brake", "reached peak brake {a} m sooner"),
    "brake_release_m": ("held the brake release {a} m longer", "released the brake {a} m quicker"),
    "brake_off_m": ("off the brake {a} m later", "off the brake {a} m earlier"),
    "entry_kmh": ("{a} km/h faster in", "{a} km/h slower in"),
    "min_kmh": ("min speed {a} km/h higher", "min speed {a} km/h lower"),
    "apex_m": ("slowest point {a} m later", "slowest point {a} m earlier"),
    "steer_peak_deg": ("{a} deg more steering", "{a} deg less steering"),
    "steer_per_g_apex": ("{a} deg more steering per g at slowest point", "{a} deg less steering per g at slowest point"),
    "yaw_peak_dps": ("car turned {a} deg/s faster", "car turned {a} deg/s slower"),
    "peak_lat_g": ("{a} g more grip used", "{a} g less grip used"),
    "coast_m": ("{a} m more coasting", "{a} m less coasting"),
    "lift_m": ("lifted {a} m longer", "lifted {a} m shorter"),
    "throttle_on_m": ("throttle pickup {a} m later", "throttle pickup {a} m earlier"),
    "full_throttle_m": ("full throttle {a} m later", "full throttle {a} m earlier"),
    "exit_kmh": ("{a} km/h faster out", "{a} km/h slower out"),
    "grip_entry_pct": ("used {a}% more grip on entry", "used {a}% less grip on entry"),
    "grip_exit_pct": ("used {a}% more grip on exit", "used {a}% less grip on exit"),
    "grip_low_pct": ("weakest stretch used {a}% more grip", "weakest stretch used {a}% less grip"),
    "line_entry_m": ("{a} m tighter at entry", "{a} m wider at entry"),
    "line_apex_m": ("{a} m tighter at slowest point", "{a} m wider at slowest point"),
    "line_exit_m": ("{a} m tighter at exit", "{a} m wider at exit"),
    "throttle_off_m": ("lifted {a} m later", "lifted {a} m earlier"),
    "lift_to_brake_m": ("lifted {a} m longer before braking", "lifted {a} m shorter before braking"),
    "speed_at_ref_brake_kmh": ("{a} km/h faster at the ref's brake point", "{a} km/h slower at the ref's brake point"),
    "speed_lost_kmh": ("scrubbed {a} km/h more", "scrubbed {a} km/h less"),
    "throttle_after_apex": ("{a}% more throttle after slowest point", "{a}% less throttle after slowest point"),
    "pickup_to_full_m": ("took {a} m longer to reach full throttle", "reached full throttle {a} m sooner"),
    "turn_in_m": ("turned in {a} m later", "turned in {a} m earlier"),
    "steer_unwind_m": ("unwound the steering {a} m later", "unwound the steering {a} m earlier"),
    "gear_apex": ("{a} gear higher at slowest point", "{a} gear lower at slowest point"),
    "upshift_m": ("upshifted {a} m later", "upshifted {a} m earlier"),
    "min_throttle": ("{a}% more minimum throttle", "{a}% less minimum throttle"),
    "throttle_lift": ("dipped the throttle {a}% after pickup", "{a}% less throttle dip after pickup"),
    "steer_corrections": ("{a} more steering corrections", "{a} fewer steering corrections"),
}


def phrase(key: str, d: float, unit: str) -> str:
    """One difference in plain words, e.g. 'braked 18 m later'."""
    if key in ("peak_brake", "min_throttle", "throttle_lift"):
        d = d * 100
    a = abs(d)
    a_txt = (f"{a:.0f}" if a >= 10 or key in ("gear_apex", "steer_corrections")
             or (unit in ("m", "km/h", "%") or key in ("peak_brake", "min_throttle", "throttle_lift")) and a >= 1
             else f"{a:.1f}")
    pos, neg = PHRASES.get(key, (f"{FEATURES[key][0].lower()} +{{a}} {unit}", f"{FEATURES[key][0].lower()} -{{a}} {unit}"))
    return (pos if d > 0 else neg).format(a=a_txt).strip()


# ---------------------------------------------------------------- finding sheets

def root_dir(args_root: Path | None) -> Path:
    return (args_root or APP.parent).resolve()


def label_sheets(root: Path) -> list[Path]:
    """First-pass label sheets and blind relabel sheets under pilot\\."""
    out = []
    for p in sorted([*(root / "pilot").glob("*/*.csv"), *(root / "pilot").glob("*/*.xlsx")]):
        if p.name.startswith("~$"):
            continue   # Excel's lock file
        if p.stem.endswith("_final"):
            continue   # final_labels.py output, not a sheet to label
        if "_label_" in p.stem or p.stem.endswith(BLIND_SUFFIXES):
            out.append(p)
    return out


BLIND_SUFFIXES = ("_blind_relabel", "_third_review")   # round 2 and round 3: both labeled blind


def is_blind(sheet: Path) -> bool:
    return sheet.stem.endswith(BLIND_SUFFIXES)


def round_of(sheet: Path) -> int:
    return 3 if sheet.stem.endswith("_third_review") else 2 if sheet.stem.endswith("_blind_relabel") else 1


def parent_rel(rel: str) -> str:
    """The first-pass sheet a blind sheet belongs to (a third review is always .csv)."""
    if rel.endswith("_third_review.csv"):
        return rel.removesuffix("_third_review.csv")      # suffix added back by the caller
    return rel.replace("_blind_relabel", "")


def first_pass_of(blind: Path) -> Path:
    return blind.with_name(blind.stem.removesuffix("_blind_relabel") + blind.suffix)


def blind_of(sheet: Path) -> Path:
    return sheet.with_name(sheet.stem + "_blind_relabel" + sheet.suffix)


def corners_for(root: Path, folder: str, ref: str) -> Path | None:
    """<session>_corners_<reference>.json for one laps folder, written by make_label_sheets.py
    into pilot/<laps folder name>/."""
    hits = sorted((root / "pilot" / folder).glob(f"*_corners_{ref}.json"))
    return hits[0] if hits else None


# ---------------------------------------------------------------- labels: sheet + backup

class Sheet:
    """One label sheet. Labels live in the xlsx; <sheet>.labels.json is the safety copy
    (written first, always), so a locked sheet never loses a label."""

    def __init__(self, path: Path):
        self.path = path
        self.backup = path.with_suffix(".labels.json")
        self.lock = threading.Lock()
        self.df = read_sheet(path)
        self.spread = {}
        if path.suffix == ".xlsx":       # older Excel sheets carry a spread tab
            try:
                sp = pd.read_excel(path, sheet_name="spread", header=1)
                self.spread = {r["corner"]: r for r in sp.to_dict("records")}
            except Exception:
                pass
        self.saved = self._read_backup()
        for item_id, lab in self.saved.items():      # backup wins where the sheet missed a save
            if not lab.get("in_sheet"):
                self._set_row(item_id, lab)
        self.pending = any(not v.get("in_sheet") for v in self.saved.values())

    def _read_backup(self) -> dict:
        if self.backup.exists():
            try:
                return json.loads(self.backup.read_text())
            except Exception:
                pass
        return {}

    def _set_row(self, item_id: str, lab: dict) -> None:
        idx = self.df.index[self.df["item_id"] == item_id]
        for c in LABEL_COLS:
            if c in lab:
                if c not in self.df:
                    self.df[c] = ""
                self.df[c] = self.df[c].astype(object)
                self.df.loc[idx, c] = lab[c]

    def labels_of(self, row: pd.Series) -> dict:
        out = {}
        for c in LABEL_COLS:
            v = row.get(c)
            out[c] = "" if v is None or (isinstance(v, float) and math.isnan(v)) else str(v)
        return out

    def is_done(self, row: pd.Series) -> bool:
        lab = self.labels_of(row)
        return bool(lab.get("cause_1") or lab.get("invalid_reason"))

    def done(self) -> int:
        return sum(self.is_done(r) for _, r in self.df.iterrows())

    def save(self, item_id: str, lab: dict) -> dict:
        with self.lock:
            lab = {c: str(lab.get(c, "") or "") for c in LABEL_COLS}
            lab["saved_at"] = datetime.now().isoformat(timespec="seconds")
            lab["in_sheet"] = False
            self.saved[item_id] = lab
            self._set_row(item_id, lab)
            self._write_backup()
            ok = self._write_sheet()
            return {"in_sheet": ok, "pending": self.pending}

    def _write_backup(self) -> None:
        tmp = self.backup.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.saved, indent=1))
        tmp.replace(self.backup)

    def _write_sheet(self) -> bool:
        """Put every unsaved label into the sheet. False if Excel has the file open."""
        try:
            if self.path.suffix == ".csv":
                tmp = self.path.with_suffix(".tmp.csv")
                self.df.to_csv(tmp, index=False)
                tmp.replace(self.path)
            else:
                self._write_xlsx()
        except PermissionError:
            self.pending = True
            return False
        for lab in self.saved.values():
            lab["in_sheet"] = True
        self.pending = False
        self._write_backup()
        return True

    def _write_xlsx(self) -> None:
        from openpyxl import load_workbook
        wb = load_workbook(self.path)
        ws = wb["label"]
        head = [c.value for c in ws[1]]
        for c in LABEL_COLS:
            if c not in head:
                ws.cell(row=1, column=len(head) + 1, value=c)
                head.append(c)
        rows = {ws.cell(row=i, column=head.index("item_id") + 1).value: i for i in range(2, ws.max_row + 1)}
        for item_id, lab in self.saved.items():
            if lab.get("in_sheet") or item_id not in rows:
                continue
            for c in LABEL_COLS:
                if c in head:
                    ws.cell(row=rows[item_id], column=head.index(c) + 1, value=lab.get(c) or None)
        wb.save(self.path)


# ---------------------------------------------------------------- traces

class Session:
    """One recorded session: its laps and corner positions, loaded on first use."""

    def __init__(self, root: Path, folder: Path, ref: str):
        cf = corners_for(root, folder.name, ref)
        if cf is None:
            raise FileNotFoundError(f"No corners file for {folder.name}: rebuild its sheets.")
        self.corners = read_corners(cf)
        self.folder = folder
        self.laps: dict[str, pd.DataFrame] = {}
        self.replay_file = ""
        self.notes = self._notes()

    def lap(self, lap_id: str) -> pd.DataFrame:
        if lap_id not in self.laps:
            path = Path(self.corners["ref_lap_file"]) if lap_id == "external" else self.folder / f"{lap_id}.csv"
            self.laps[lap_id] = resample_by_distance(load_lap(path))
        return self.laps[lap_id]

    def where(self, cx_name: str, c_name: str) -> tuple[dict, dict]:
        cx = next(x for x in self.corners["complexes"] if x["name"] == cx_name)
        return cx, next(c for c in cx["corners"] if c["name"] == c_name)

    def outline(self, lap: pd.DataFrame) -> dict | None:
        """The whole track from one lap's GPS (every 8 m), and where each corner is,
        for the small whole-track map. Cached per session."""
        if getattr(self, "_outline", None) is None:
            if lap[["lat", "lon"]].isna().all().any():
                return None
            pts = lap.iloc[::8]
            corners = [{"name": c["name"], "start_m": c["start_m"], "end_m": c["end_m"]}
                       for cx in self.corners["complexes"] for c in cx["corners"]]
            self._outline = {"dist": [int(x) for x in pts["dist"]],
                             "lat": [round(float(x), 7) for x in pts["lat"]],
                             "lon": [round(float(x), 7) for x in pts["lon"]], "corners": corners}
        return self._outline

    def grip(self, corner: str) -> dict | None:
        """This corner's grip limit from make_label_sheets; the whole-track limit for sheets
        built before per-corner limits; None for sheets built before grip use."""
        return (self.corners.get("grip_limit_by_corner") or {}).get(corner) or self.corners.get("grip_limit") or None

    def ref_source(self) -> dict:
        """Telemetry, or video with its measured error (only an outside reference can be video)."""
        return self.corners.get("ref_source") or lap_source(self.corners.get("ref_lap_file"))

    def spread(self, corner: str) -> dict:
        return (self.corners.get("spread") or {}).get(corner, {})

    def input_spread(self, c: dict, ref_id: str) -> dict:
        """Normal lap-to-lap spread of every input in one corner (variance_settings.json, like
        make_label_sheets and the live recap), over every lap in the session, so new evidence gets a spread
        too without rebuilding the sheets. Cached per corner."""
        key = (c["name"], c["start_m"], ref_id)
        cache = self.__dict__.setdefault("_xspread", {})
        if key not in cache:
            ff = corner_features(segment(self.lap(ref_id), c["start_m"], c["end_m"]))
            rows = []
            for p in sorted(self.folder.glob("*_lap*.csv")):
                try:
                    seg = segment(self.lap(p.stem), c["start_m"], c["end_m"])
                    rows.append({**corner_features(seg, self.grip(c["name"])), **extra_features(seg, ff)})
                except Exception:
                    continue
            df = pd.DataFrame(rows)
            out = {}
            for k in FEATURES:
                v = df[k].dropna() if k in df else pd.Series(dtype=float)
                sp = normal_spread(v.tolist())
                if sp is not None:
                    out[k] = round(sp, 2)
            cache[key] = out
        return cache[key]

    def length(self) -> float:
        """The lap length in meters: iRacing's own, else the furthest this session's fastest runs got."""
        return cs.track_info(self.folder)[0] or max(float(self.lap(c["ref_lap"])["dist"].max()) for _, c in cs.corner_list(self.corners))

    def usual(self, c: dict) -> dict:
        """Your normal spread in one corner when the other lap isn't from this session (case study)."""
        return {**self.spread(c["name"]), **self.input_spread(c, c["ref_lap"])}

    def _notes(self) -> dict:
        """Your 'felt / tried' notes from the finish panel, by section."""
        p = self.folder / "session_notes.json"
        out: dict[str, str] = {}
        if p.exists():
            try:
                for entry in json.loads(p.read_text()).values():
                    self.replay_file = (entry.get("files") or {}).get("replay") or self.replay_file
                    for k, v in (entry.get("notes") or {}).items():
                        if v and str(v).strip() not in {"-", ""}:
                            out[k] = str(v).strip()
            except Exception:
                pass
        return out


def lap_number(lap_id: str) -> str:
    return str(lap_id).rsplit("_lap", 1)[-1].lstrip("0") or "0"


def _clean(x):
    if x is None:
        return None
    if isinstance(x, (np.integer,)):
        return int(x)
    if isinstance(x, (np.floating, float)):
        return None if math.isnan(float(x)) else round(float(x), 3)
    if isinstance(x, (np.bool_,)):
        return bool(x)
    return x


SPIN_SLIP = 0.05        # engine turning 5% faster than this gear's no-spin speed = rear wheels spinning
SLIDE_DPS = 6.0         # turning this much faster (deg/s) than sideways grip explains = sliding
SLIDE_SHARE = 0.20      # ... and by at least this share of the expected turn rate


def grip_flags(lap: pd.DataFrame) -> np.ndarray:
    """1 where the car spins its rear wheels or slides while you're on the throttle, else 0.
    iRacing has no "TC active" channel, so this is estimated:
      wheelspin: rpm vs speed above this gear's normal ratio (its 10th percentile on throttle);
      slide: yaw rate above what sideways g explains at this speed (yaw = lat accel / speed)."""
    v = np.maximum(lap["speed"].values / 3.6, 0.1)
    thr = lap["throttle"].values
    on = (thr > 0.2) & (v > 40 / 3.6)
    flag = np.zeros(len(lap), dtype=bool)
    if "rpm" in lap and not np.isnan(lap["rpm"].values).all():
        ratio, gear = lap["rpm"].values / v, lap["gear"].values
        for g in np.unique(gear[on & (gear > 0)]):
            m = on & (gear == g)
            if m.sum() >= 30:
                flag |= m & (ratio > np.nanpercentile(ratio[m], 10) * (1 + SPIN_SLIP))
    expect = np.abs(lap["lat_g"].values * 9.80665 / v * 180 / np.pi)
    excess = np.abs(lap["yaw_rate"].values) - expect
    flag |= on & (excess > SLIDE_DPS) & (excess > SLIDE_SHARE * expect)
    # ignore single-meter blips: keep runs of 3 m or more
    k = np.convolve(flag.astype(float), np.ones(3), "same")
    keep = np.convolve((k >= 3).astype(float), np.ones(3), "same") > 0
    return (flag & keep).astype(int)


def sampled(lap: pd.DataFrame, grid: np.ndarray, cols: list[str]) -> dict:
    """The lap's channels at each grid point, ready for the page."""
    d, tr = lap["dist"].values, {}
    for col in cols:
        if col not in lap:
            continue
        v = lap[col].values.astype(float)
        if np.isnan(v).all():
            continue
        if col in ("abs", "grip"):   # on/off flags: nearest meter, 0 or 1
            idx = np.clip(np.searchsorted(d, grid, side="right") - 1, 0, len(d) - 1)
            tr[col] = [None if math.isnan(x) else int(x > 0.5) for x in v[idx]]
        elif col == "gear":
            idx = np.clip(np.searchsorted(d, grid, side="right") - 1, 0, len(d) - 1)
            tr[col] = [int(x) for x in v[idx]]
        else:
            nd = 7 if col in ("lat", "lon") else 3
            tr[col] = [None if math.isnan(x) else round(float(x), nd) for x in np.interp(grid, d, v)]
    return tr


def traces(run: pd.DataFrame, ref: pd.DataFrame, a: float, b: float, step: int = STEP_M) -> dict:
    grid = np.arange(math.ceil(max(a, run["dist"].iloc[0], ref["dist"].iloc[0])),
                     math.floor(min(b, run["dist"].iloc[-1], ref["dist"].iloc[-1])) + 1, step)
    out = {"dist": grid.tolist()}
    for name, lap in (("run", run), ("ref", ref)):
        out[name] = sampled(lap.assign(grip=grip_flags(lap)), grid, ["speed", "throttle", "brake", "steer", "yaw_rate", "gear", "lat", "lon", "abs", "grip"])
    out["line"] = line_offset(out["run"], out["ref"], step)
    t_run = np.interp(grid, run["dist"].values, run["t"].values)
    t_ref = np.interp(grid, ref["dist"].values, ref["t"].values)
    gap = (t_run - t_ref)
    out["gap"] = [round(float(x), 3) for x in gap - gap[0]]
    return out


def extra_features(seg: pd.DataFrame, ref_f: dict) -> dict:
    """Evidence beyond corner_features. Positions are meters from the corner start;
    two of them are read at the reference's own brake point and apex, so laps compare."""
    d = seg["dist"].values - seg["dist"].values[0]
    v, thr, brake = seg["speed"].values, seg["throttle"].values, seg["brake"].values
    f: dict[str, float] = {}
    if len(seg) < 3:
        return f
    on = np.flatnonzero(brake > PEDAL_ON)
    stop = on[0] if on.size else int(np.argmin(v))
    pre = thr[:stop + 1]
    if pre.size and pre[0] >= FULL_THROTTLE:       # lifting before the brakes (or before the slowest point)
        off = np.flatnonzero(pre < FULL_THROTTLE)
        f["throttle_off_m"] = float(d[off[0]]) if off.size else np.nan
        if on.size and off.size:
            f["lift_to_brake_m"] = float(d[on[0]] - d[off[0]])
    rb = ref_f.get("brake_on_m")
    if rb is not None and rb == rb:
        f["speed_at_ref_brake_kmh"] = float(np.interp(rb, d, v))
    f["speed_lost_kmh"] = float(v[0] - v.min())
    ra = ref_f.get("apex_m")
    if ra is not None and ra == ra and (d >= ra).any():
        f["throttle_after_apex"] = float(thr[d >= ra].mean() * 100)
    st = seg["steer"].values
    if not np.isnan(st).all():
        ti = turn_in(d, st, seg["yaw_rate"].values, int(np.argmin(v)))
        if ti is not None:
            f["turn_in_m"] = ti
        un = steer_unwind(d, st)
        if un is not None:
            f["steer_unwind_m"] = un
    cf = corner_features(seg)
    if cf.get("full_throttle_m") == cf.get("full_throttle_m") and cf.get("throttle_on_m") == cf.get("throttle_on_m"):
        f["pickup_to_full_m"] = float(cf["full_throttle_m"] - cf["throttle_on_m"])
    return f


def steer_unwind(d: np.ndarray, steer: np.ndarray, keep: float = 0.8) -> float | None:
    """Where you start opening your hands: first point after peak steering where the wheel
    (smoothed over ~5 m) is back below 80% of that peak. None if it never unwinds here."""
    a = np.abs(pd.Series(steer).rolling(5, center=True, min_periods=1).mean().values)
    if np.isnan(a).all() or np.nanmax(a) < TURN_IN_MIN_DEG:
        return None
    i = int(np.nanargmax(a))
    after = np.flatnonzero(a[i:] < keep * a[i])
    return float(d[i + after[0]]) if after.size else None


def turn_in(d: np.ndarray, steer: np.ndarray, yaw: np.ndarray, i_min: int) -> float | None:
    """Where the turn starts, from steering and yaw rate together.

    Each is scaled to its peak in the corner and the two are averaged (lightly smoothed):
    steering is what you do, yaw rate is the car answering. The rise into the most turning
    before the slowest point (+20 m) runs from the least turning before it (so a lap still turning from the previous
    corner counts from where it straightened most). Turn-in is where that rise began: its
    steepest part, followed straight back down to the low point (so slow drift and small
    wiggles before the turn don't count).
    """
    if np.isnan(steer).all() or np.nanmax(np.abs(steer)) < TURN_IN_MIN_DEG:
        return None
    s = np.abs(np.nan_to_num(steer)) / np.nanmax(np.abs(steer))
    y = np.abs(np.nan_to_num(yaw))
    y = y / y.max() if y.max() > 0 else s
    k = np.ones(TURN_IN_SMOOTH) / TURN_IN_SMOOTH
    raw = np.pad((s + y) / 2, TURN_IN_SMOOTH // 2, mode="edge")     # no dip at the ends
    c = np.convolve(raw, k, mode="valid")[:len(d)]
    end = min(len(c), i_min + 20)                   # turning in happens before the slowest point
    p = int(np.argmax(c[:end]))                     # the most turning up to there
    lo = int(np.argmin(c[:p + 1]))                  # the least turning before it
    rise = c[p] - c[lo]
    if rise <= 0.05:
        return None
    a = lo + int(np.argmax(c[lo:p + 1] >= c[lo] + rise / 3))
    hi = lo + int(np.argmax(c[lo:p + 1] >= c[lo] + rise * 2 / 3))
    slope = np.gradient(c)
    m = lo + int(np.argmax(slope[lo:hi + 1]))       # steepest point of the rise
    if slope[m] <= 0:
        return float(d[a])
    m = max(m, lo)
    start = m - (c[m] - c[lo]) / slope[m]           # follow that slope back down to the low point
    return float(np.interp(np.clip(start, lo, m), np.arange(len(d)), d))


def time_phases(run_seg: pd.DataFrame, ref_seg: pd.DataFrame, ff: dict) -> list[dict]:
    """Where in the corner the time went, split at the reference's slowest point and its
    full throttle: entry (to the slowest point), exit (to full throttle), then the run
    to the next braking zone."""
    d_run = run_seg["dist"].values - run_seg["dist"].values[0]
    d_ref = ref_seg["dist"].values - ref_seg["dist"].values[0]
    if len(d_run) < 3 or len(d_ref) < 3:
        return []
    end = float(min(d_run[-1], d_ref[-1]))
    t_run = lambda x: float(np.interp(x, d_run, run_seg["t"].values) - run_seg["t"].values[0])
    t_ref = lambda x: float(np.interp(x, d_ref, ref_seg["t"].values) - ref_seg["t"].values[0])
    gap = lambda x: t_run(x) - t_ref(x)
    cuts = [0.0]
    for x in (ff.get("apex_m"), ff.get("full_throttle_m")):
        if x is not None and x == x and cuts[-1] + PHASE_MIN_M <= x <= end - PHASE_MIN_M:
            cuts.append(float(x))
    cuts.append(end)
    names = {2: ["whole corner"], 3: ["entry", "exit"], 4: ["entry", "exit", "full throttle"]}[len(cuts)]
    if len(cuts) == 3 and ff.get("apex_m") != cuts[1]:
        names = ["entry and exit", "full throttle"]
    return [{"name": n, "from_m": round(a), "to_m": round(b), "s": round(gap(b) - gap(a), 3)}
            for n, a, b in zip(names, cuts, cuts[1:])]


def line_offset(run: dict, ref: dict, step: int = STEP_M) -> list | None:
    """Sideways gap between your line and the reference at each point of the traces,
    in meters. + = toward the inside of the bend the reference is in at that point
    (bend direction from its heading change over about 40 m, held through straights)."""
    if not all(k in d for d in (run, ref) for k in ("lat", "lon")):
        return None
    la = lambda tr, k: np.array([np.nan if v is None else v for v in tr[k]], dtype=float)
    lat0 = np.nanmean(la(ref, "lat"))
    xy = lambda tr: np.column_stack([(la(tr, "lon") - np.nanmean(la(ref, "lon"))) * 111_320 * np.cos(np.radians(lat0)),
                                     (la(tr, "lat") - lat0) * 110_540])
    a, b = xy(run), xy(ref)
    if len(b) < 25 or np.isnan(b).all():
        return None
    h = np.gradient(b, axis=0)
    h /= np.maximum(np.linalg.norm(h, axis=1, keepdims=True), 1e-9)
    gap = a - b
    side = h[:, 0] * gap[:, 1] - h[:, 1] * gap[:, 0]                 # + = left of the reference
    sign = bend_side(b, step)
    inside = side * sign
    return [None if x != x else round(float(x), 2) for x in inside]


def video_ranges(source: dict, a: float, b: float) -> dict:
    """Rough 95% ranges (+/-) for a lap read from video: corner time, part of a corner, and the line
    along the shown stretch. Empty for telemetry."""
    if source.get("source") != "video":
        return {}
    return {"time_ci": TOO_CLOSE_X * time_error(source), "phase_ci": TOO_CLOSE_X * time_error(source, "phase_error_s"),
            "line_ci": [[d, round(TOO_CLOSE_X * e, 2)] for d, e in source.get("line_error") or [] if a - 25 <= d <= b + 25]}


def too_close(source: dict, delta_s: float) -> bool:
    """A time gap a video lap can't tell from its own reading error."""
    return source.get("source") == "video" and abs(delta_s) <= TOO_CLOSE_X * time_error(source)


def ref_info(source: dict, c: dict, delta_s: float, a: float, b: float) -> dict:
    """What the page needs to know about the reference in one corner: who, and how far to trust it."""
    line_err = line_error(source, c["start_m"], c["end_m"])
    return {"source": source["source"], "name": source.get("name", ""), "line_error": line_err,
            "line_rough": line_err is None or line_err > LINE_ROUGH_M,
            "too_close": too_close(source, delta_s), **video_ranges(source, a, b)}


def feature_table(run_seg: pd.DataFrame, ref_seg: pd.DataFrame, row: pd.Series, spread: dict,
                  grip: dict | None = None, source: dict | None = None, span: tuple[float, float] | None = None) -> list[dict]:
    """Every input: your run, the reference, the difference. Against a lap read from video, inputs it
    can't show are left out, and a difference within its error is marked too_close (never highlighted)."""
    video = (source or {}).get("source") == "video"
    errors, blind = (source or {}).get("error") or {}, set((source or {}).get("not_measured") or [])
    rf, ff = corner_features(run_seg, grip), corner_features(ref_seg, grip)
    rf.update(extra_features(run_seg, ff))
    ff.update(extra_features(ref_seg, ff))
    if video and span:
        errors = {**errors, **line_feature_errors(source, *span, ff.get("apex_m"))}
    rows = []
    brakes = [f.get("brake_on_m") == f.get("brake_on_m") for f in (rf, ff)]
    other_lift = {"throttle_off_m", "lift_to_brake_m"} - {lift_input(*brakes)}
    for k, (label, unit) in FEATURES.items():
        if video and (k in blind or k == "lift_to_brake_m" and {"throttle_off_m", "brake_on_m"} & blind):
            continue
        if k.startswith("line_"):
            d = _clean(row.get(f"d_{k}"))
            run_v = ref_v = None
        else:
            run_v, ref_v = _clean(rf.get(k)), _clean(ff.get(k))
            d = None if run_v is None or ref_v is None else round(run_v - ref_v, 3)
        if d is None:
            continue
        normal = _clean(spread.get(k)) if spread else None
        edge = float(variance_settings()["outside_usual_x"])
        err = errors.get(k) if video else None
        close = bool(err) and 0 < abs(d) <= TOO_CLOSE_X * err
        clear = normal is not None and abs(d) > max(edge * normal, 1e-9) and not close
        rows.append({"key": k, "label": label, "unit": unit, "run": run_v, "ref": ref_v, "diff": d,
                     "says": phrase(k, d, unit) if d else "same",
                     "part_of_brake": k in other_lift,      # kept for the AI Coach's inputs, not shown as evidence
                     "normal": normal, "clear": bool(clear), "edge": edge,
                     "too_close": close, "ci": TOO_CLOSE_X * err if err is not None else None, "score": abs(d) / normal if normal else 0.0})
    return rows


# ---------------------------------------------------------------- the app

class State:
    def __init__(self, root: Path):
        self.root = root
        self.sheets: dict[str, Sheet] = {}
        self.sessions: dict[tuple[str, str], Session] = {}
        self.lap_folders: dict[str, Path] = {}
        self.stretches: dict[str, tuple] = {}       # My lines: session -> (its files' signature, its runs)
        self.studies: dict[tuple, list] = {}
        self.lines_lock = threading.Lock()
        self.profile_lock = threading.Lock()
        self.found_corners: dict[tuple, tuple] = {}      # profile only: corners of tracks without a label sheet
        self.lock = threading.Lock()

    def path_of(self, rel: str) -> Path:
        p = (self.root / rel).resolve()
        if self.root not in p.parents or p.suffix not in (".csv", ".xlsx"):
            raise ValueError("bad sheet")
        return p

    def sheet(self, rel: str) -> Sheet:
        with self.lock:
            if rel not in self.sheets:
                self.sheets[rel] = Sheet(self.path_of(rel))
            return self.sheets[rel]

    def folder_of(self, lap_id: str) -> Path | None:
        """The laps folder that holds <lap_id>.csv. A sheet may mix several sessions."""
        if lap_id not in self.lap_folders:
            guess = self.root / "laps" / lap_id.rsplit("_lap", 1)[0]
            if (guess / f"{lap_id}.csv").exists():
                self.lap_folders[lap_id] = guess
            else:
                hit = next(iter(sorted((self.root / "laps").glob(f"*/{lap_id}.csv"))), None)
                if hit is None:
                    return None
                self.lap_folders[lap_id] = hit.parent
        return self.lap_folders[lap_id]

    def session_of(self, row: pd.Series) -> Session:
        folder = self.folder_of(str(row["lap"]))
        if folder is None:
            raise FileNotFoundError(f"Lap {row['lap']} not found in laps\\.")
        ref = str(row.get("reference", "best_lap")).split(":", 1)[0]
        key = (folder.name, ref)
        with self.lock:
            if key not in self.sessions:
                self.sessions[key] = Session(self.root, folder, ref)
            return self.sessions[key]

    def missing(self, sh: Sheet) -> list[str]:
        """Laps folders this sheet needs that have no corners file yet."""
        out = set()
        for _, row in sh.df.iterrows():
            folder = self.folder_of(str(row["lap"]))
            ref = str(row.get("reference", "best_lap")).split(":", 1)[0]
            if folder is None:
                out.add(str(row["lap"]).rsplit("_lap", 1)[0])
            elif corners_for(self.root, folder.name, ref) is None:
                out.add(folder.name)
        return sorted(out)

    # ---- home page
    def home(self) -> dict:
        items = []
        for p in label_sheets(self.root):
            rel = p.relative_to(self.root).as_posix()
            try:
                sh = self.sheet(rel)
                n, done = len(sh.df), sh.done()
                invalid = sum(bool(sh.labels_of(r).get("invalid_reason")) for _, r in sh.df.iterrows())
                missing = self.missing(sh)
            except Exception as e:  # noqa: BLE001
                items.append({"sheet": rel, "error": f"Can't read: {e}"})
                continue
            blind = is_blind(p)
            refs = sh.df["reference"].astype(str).str.split(":").str[0] if "reference" in sh.df else pd.Series(["best_lap"])
            ref_kind = refs.mode().iloc[0] if len(refs) else "best_lap"
            sessions = sorted({str(x).rsplit("_lap", 1)[0] for x in sh.df["lap"]})
            entry = {"sheet": rel, "session": p.parent.name, "name": p.stem, "blind": blind, "round": round_of(p),
                     "n": n, "done": done, "invalid": invalid, "ready": not missing, "missing": missing, "pending": sh.pending,
                     "mixed": len(sessions) > 1, "n_sessions": len(sessions), "ref_kind": ref_kind,
                     "driven": max((cs.driven_at(x) for x in sessions), default="") or cs.driven_at(p.parent.name),
                     "mtime": p.stat().st_mtime, "pro": is_pro_sheet(p),
                     "old": ref_kind != CURRENT_REFERENCE and not is_pro_sheet(p)}
            if entry["pro"]:
                entry["source"] = self._pro_source(sh)
            if not blind:
                bp = blind_of(p)
                entry["has_blind"] = bp.exists()
                entry["has_third"] = third_of(p).exists()
                entry["third_ready"] = 0          # disagreements waiting for a third review
                if bp.exists() and not entry["has_third"]:
                    try:
                        b = self.sheet(bp.relative_to(self.root).as_posix())
                        if b.done() >= len(b.df):
                            entry["third_ready"] = len(disagreements(sh.df, b.df))
                    except Exception:  # noqa: BLE001
                        pass
                last = max((v.get("saved_at", "") for v in sh.saved.values()), default="")
                entry["relabel_from"] = ((datetime.fromisoformat(last) + timedelta(days=RELABEL_WAIT_DAYS))
                                         .strftime("%a %d %b") if last else "")
            items.append(entry)
        try:
            gold = golden_items(self.root)
            golden = {"total": len(gold), "ideas": coverage(gold),
                      "items": [{k: g[k] for k in ("item_id", "sheet", "index", "corner", "size", "corner_delta_s", "ideas", "why", "pro")}
                                | {"cause": g["labels"].get("cause_1", ""), "direction": g["labels"].get("direction", "")}
                                for g in gold]}
        except Exception as e:  # noqa: BLE001
            golden = {"error": str(e)}
        cur = self._current(items)
        fresh = self._fresh_runs(cur)
        return {"sheets": cur, "rubric": RUBRIC_VERSION, "golden": golden, "label_days": self.label_days(cur),
                "next_coach": self.next_coach(fresh), "relabels": self.relabels(cur, fresh or {})}

    def _pro_source(self, sh: Sheet) -> dict:
        """Who the outside reference is and whether it was read from video, for the home page."""
        try:
            se = self.session_of(sh.df.iloc[0])
            s = se.ref_source()
            corners = [c for cx in se.corners["complexes"] for c in cx["corners"]]
            return {"source": s.get("source"), "name": s.get("name", ""), "score": video_score(s, corners)}
        except Exception:  # noqa: BLE001
            return {}

    def _fresh_runs(self, sheets: list[dict]) -> dict[str, str] | None:
        """Runs (lap and corner) labeled for the next milestone, with their size (coach_scores.json "next"): first-pass
        labels made under the current rubric with the 4-field evidence, not golden, not a mixed set. None: no milestone set."""
        need = load_coach_scores().get("next") or {}
        if not need.get("since_local"):
            return None
        out: dict[str, str] = {}
        taught = golden_runs(self.root)       # a run the coach learns from can't test it, even in another sheet
        for e in sheets:
            if e["blind"] or e.get("round") == 3 or e.get("mixed") or e.get("pro"):   # pro labels stay apart
                continue
            try:
                sh = self.sheet(e["sheet"])
            except Exception:  # noqa: BLE001
                continue
            for _, r in sh.df.iterrows():
                lab, item = sh.labels_of(r), str(r["item_id"])
                # labels synced from the remote page keep its UTC time; labels made here use local time
                since = need.get("since_utc", "") if lab.get("labeled_on") == "remote" else need["since_local"]
                if (not lab.get("cause_1") or run_of(item) in taught or "First fault:" not in lab.get("evidence", "")
                        or (sh.saved.get(item, {}).get("saved_at") or "") < since):
                    continue
                out[run_of(item)] = str(r.get("size"))
        return out

    @staticmethod
    def next_coach(fresh: dict[str, str] | None) -> dict:
        """How many fresh labels there are, for the home page's next milestone."""
        if fresh is None:
            return {}
        sizes = list(fresh.values())
        return {"fresh": len(sizes), "fine_tune": sizes.count("fine_tune"), "easy_win": sizes.count("easy_win")}

    def relabels(self, sheets: list[dict], fresh: dict[str, str]) -> list[dict]:
        """Every blind relabel, oldest first: how often you picked the same main cause twice. Losses above the corner's
        normal spread ("real") carry the 90% bar; tiny ones are counted apart (Albert, Dec 26). No score until it's finished.
        "fresh": made from the labels the next milestone asks for."""
        out = []
        for e in sheets:
            if e.get("round") != 2 or e.get("pro"):
                continue
            try:
                first, again = self.sheet(parent_rel(e["sheet"])), self.sheet(e["sheet"])
            except Exception:  # noqa: BLE001
                continue
            days = [v.get("saved_at") or "" for v in again.saved.values()]
            runs = [run_of(str(x)) for x in again.df["item_id"]]
            r = {"sheet": e["sheet"], "n": e["n"], "done": e["done"], "day": max(days, default="")[:10],
                 "fresh": bool(runs) and sum(x in fresh for x in runs) > len(runs) / 2}
            if e["n"] and e["done"] >= e["n"]:
                second = {str(x["item_id"]): again.labels_of(x) for _, x in again.df.iterrows()}
                r |= {"real": 0, "real_same": 0, "tiny": 0, "tiny_same": 0}
                for (_, x), tiny in zip(first.df.iterrows(), is_tiny(first.df)):
                    a, b = first.labels_of(x), second.get(str(x["item_id"]), {})
                    if not a.get("cause_1") or not b.get("cause_1"):       # invalid, or not in the relabel
                        continue
                    kind = "tiny" if tiny else "real"
                    r[kind] += 1
                    r[kind + "_same"] += a["cause_1"] == b["cause_1"]
            out.append(r)
        return sorted(out, key=lambda r: r["day"] or "9999")

    def label_days(self, sheets: list[dict]) -> list[dict]:
        """Corners labeled per day on first-pass sheets, for the home page's progress chart (Albert, Dec 16).
        A run counts once, on the day it was first labeled, even if it sits in several sheets (a mixed sheet repeats
        labels from others). The day comes from saved_at in the sheet's backup; no date anywhere counts as "earlier"."""
        runs: dict[str, tuple[str, bool]] = {}
        for e in sheets:
            if e["blind"] or e.get("round") == 3 or e.get("pro"):
                continue
            try:
                sh = self.sheet(e["sheet"])
            except Exception:  # noqa: BLE001
                continue
            for _, r in sh.df.iterrows():
                lab, item = sh.labels_of(r), str(r["item_id"])
                if not (lab.get("cause_1") or lab.get("invalid_reason")):
                    continue
                day = (sh.saved.get(item, {}).get("saved_at") or "")[:10] or "earlier"
                was_day, was_valid = runs.get(run_of(item), (day, False))
                runs[run_of(item)] = (min(day, was_day), was_valid or not lab.get("invalid_reason"))   # digits sort before "earlier"
        days: dict[str, list[int]] = {}
        for day, valid in runs.values():
            days.setdefault(day, [0, 0])[0 if valid else 1] += 1
        order = sorted(days, key=lambda k: "" if k == "earlier" else k)
        return [{"day": k, "valid": days[k][0], "invalid": days[k][1]} for k in order]

    @staticmethod
    def _current(items: list[dict]) -> list[dict]:
        """One sheet per session: the newest one built the current way. Older sheets
        stay listed (tagged old setup) only if they hold labels; leftovers are hidden."""
        firsts = [e for e in items if "error" not in e and not e["blind"]]
        keep = set()
        for folder in {e["session"] for e in firsts}:
            pro = [e for e in firsts if e["session"] == folder and e.get("pro")]
            if pro:                          # laps vs another driver: listed beside your own sheet, never replacing it
                keep |= {max(pro, key=lambda e: e["mtime"])["sheet"], *(e["sheet"] for e in pro if e["done"])}
            mine = [e for e in firsts if e["session"] == folder and not e.get("pro")]
            cur = [e for e in mine if not e["old"]]
            if cur:
                newest = max(cur, key=lambda e: e["mtime"])
                keep.add(newest["sheet"])
            for e in mine:
                if e["done"] > 0:
                    keep.add(e["sheet"])
                    e["old"] = e["old"] or (bool(cur) and e["sheet"] != newest["sheet"])
        out = []
        for e in items:
            if "error" in e:
                continue
            parent = parent_rel(e["sheet"]) if e["blind"] else e["sheet"]
            if e.get("round") == 3:      # match the first pass whatever its file type
                parent = next((k for k in keep if k.rsplit(".", 1)[0] == parent), parent)
            if parent in keep:
                if e["blind"]:
                    e["old"] = next((f["old"] for f in firsts if f["sheet"] == parent), False)
                out.append(e)
        # most recently driven session first (Albert, Dec 22); inside a session, the current sheet on top
        out.sort(key=lambda e: (e["old"], bool(e.get("pro")), e.get("round", 1), e["sheet"]))
        out.sort(key=lambda e: (e.get("driven", ""), e["session"]), reverse=True)
        return out

    # ---- one item
    def item(self, rel: str, i: int, step: int = STEP_M) -> dict:
        """One run for the labeling screen. step = meters between trace points (the AI Coach reads finer)."""
        sh = self.sheet(rel)
        i = max(0, min(i, len(sh.df) - 1))
        row = sh.df.iloc[i].copy()
        se = self.session_of(row)
        cx, c = se.where(row["complex"], row["corner"])
        run = se.lap(row["lap"])
        ref_id = str(row.get("reference", "")).split(":", 1)[-1] or cx["ref_lap"]
        ref = se.lap(ref_id)
        a, b = cx["start_m"] - MARGIN_M, cx["end_m"] + MARGIN_M
        info = {k: _clean(row.get(k)) for k in
                ["item_id", "lap", "complex", "corner", "reference", "corner_delta_s", "complex_delta_s",
                 "corner_vs_median_s", "gate_s", "over_gate", "size", "obvious_mistake", "gap_grows_at_m",
                 "offtrack_here", "replay"]}
        info["lap_no"] = lap_number(row["lap"])
        info["ref_lap_no"] = ref_id.rsplit("_lap", 1)[-1].lstrip("0") if "_lap" in ref_id else ref_id
        info["session"] = se.folder.name
        info["turns_confirmed"] = se.corners.get("turns_confirmed", True)    # older sheets: not marked
        source = se.ref_source() if ref_id == "external" else {"source": "telemetry"}
        info["ref_source"] = ref_info(source, c, float(row["corner_delta_s"]), a, b)
        info["pro"] = is_pro_sheet(sh.path)
        info["replay_file"] = se.replay_file
        staged = row.get("experiment_cause")
        staged = "" if staged is None or (isinstance(staged, float) and math.isnan(staged)) else str(staged)
        labels = sh.labels_of(row)
        corner_nums = set(str(row["corner"]).replace("-", " ").split())
        note = next((v for k, v in se.notes.items() if k.split(" ")[0] == row["complex"]
                     or corner_nums & set(k.replace("(", " ").replace(")", " ").replace("-", " ").split())), "")
        spread = se.spread(row["corner"]) or (sh.spread.get(row["corner"], {}) if sh.df["lap"].map(
            lambda x: str(x).rsplit("_lap", 1)[0]).nunique() == 1 else {})
        run_c, ref_c = segment(run, c["start_m"], c["end_m"]), segment(ref, c["start_m"], c["end_m"])
        for k, v in cs.line_row(run_c, ref_c).items():       # measured now: older sheets can have inside and outside swapped
            if v == v:
                row[k] = v
        return {
            "i": i, "n": len(sh.df), "done": sh.done(), "blind": is_blind(sh.path), "round": round_of(sh.path),
            "info": info, "labels": labels, "pending": sh.pending,
            # what you were asked to stage: shown only after the item is labeled, so it can't bias you
            "staged": staged if labels.get("cause_1") or labels.get("invalid_reason") else ("hidden" if staged else ""),
            "corner": {"start_m": c["start_m"], "end_m": c["end_m"]},
            "complex_span": {"start_m": cx["start_m"], "end_m": cx["end_m"]},
            "traces": traces(run, ref, a, b, step),
            "track": se.outline(ref),
            "features": feature_table(run_c, ref_c, row, {**spread, **se.input_spread(c, ref_id)}, se.grip(c["name"]), source, (c["start_m"], c["end_m"])),
            "phases": time_phases(run_c, ref_c, corner_features(ref_c)),
            "note": note,
            "status": [sh.is_done(r) for _, r in sh.df.iterrows()],
            "golden_status": [sh.labels_of(r).get("golden") == "yes" for _, r in sh.df.iterrows()],
        }

    def save(self, rel: str, item_id: str, labels: dict) -> dict:
        where = labels.get("labeled_on") or "home"
        if labels.get("invalid_reason"):
            labels = {"invalid_reason": labels["invalid_reason"], "notes": labels.get("notes", "")}
        elif labels.get("cause_1") not in LABELS:
            raise ValueError("Pick a cause first.")
        if labels.get("golden") == "yes" and round_of(self.path_of(rel)) > 1:
            labels = {**labels, "golden": "", "golden_ideas": "", "golden_why": ""}   # golden is marked on the first pass only
        if labels.get("golden") == "yes" and not labels.get("golden_ideas"):
            raise ValueError("Tick at least one idea this golden example shows.")
        labels = {**labels, "labeled_on": where}
        return self.sheet(rel).save(item_id, labels)

    def ungold(self, rel: str, item_id: str) -> dict:
        """Take an item out of the golden examples (its cause label stays)."""
        sh = self.sheet(rel)
        row = sh.df[sh.df["item_id"] == item_id]
        if row.empty:
            raise ValueError("Item not found in that sheet.")
        lab = {**sh.labels_of(row.iloc[0]), **sh.saved.get(item_id, {})}
        lab.update({"golden": "", "golden_ideas": "", "golden_why": ""})
        return sh.save(item_id, lab)

    # ---- examples tab: the shortlist for the AI Coach's prompt, to keep or reject
    def examples(self) -> dict:
        """Every shortlisted example with where it sits in your sheets, your label and your choice so far."""
        tiers, picks = er.load_tiers(), er.load_picks(self.root)
        want = {e["item_id"] for e in tiers["examples"]}
        found = {}
        for p in label_sheets(self.root):
            if is_blind(p) or is_pro_sheet(p):
                continue
            rel = p.relative_to(self.root).as_posix()
            try:
                df = self.sheet(rel).df
            except Exception:  # noqa: BLE001
                continue                                # an unreadable sheet already shows on the home page
            if not want & set(df["item_id"]) or df["lap"].map(lambda x: str(x).rsplit("_lap", 1)[0]).nunique() > 1:
                continue                                # mixed sheets are relabeled blind: never show answers from them
            for i, (_, row) in enumerate(df.iterrows()):
                if row["item_id"] in want:
                    lab = self.sheet(rel).labels_of(row)
                    found[row["item_id"]] = {"sheet": rel, "index": i, "corner_delta_s": _clean(row.get("corner_delta_s")),
                                             **{k: lab[k] for k in ("cause_1", "direction", "cause_2", "evidence")}}
        out = [{**e, **found.get(e["item_id"], {}), "pick": picks.get(e["item_id"], {}).get("pick", ""),
                "reason": picks.get(e["item_id"], {}).get("reason", "")} for e in tiers["examples"]]
        return {"tiers": tiers["tiers"], "examples": out}

    # ---- case study: your fastest laps and corners vs an outside lap (read-only, nothing is saved)
    def case_groups(self) -> list[dict]:
        """Every track, car and iRacing season you have sheets for, most recently driven first."""
        groups: dict[str, list[str]] = {}
        for p in sorted((self.root / "laps").glob("*/")):
            if corners_for(self.root, p.name, CURRENT_REFERENCE):
                groups.setdefault(dp.comparable_group(p.name), []).append(p.name)
        out = [{"group": g, "sessions": sorted(ss, key=cs.driven_at, reverse=True), "refs": dp.comparable_outside(self.root, ss)}
               for g, ss in groups.items()]
        return sorted(out, key=lambda e: cs.driven_at(e["sessions"][0]), reverse=True)

    def own_session(self, name: str) -> Session:
        with self.lock:
            key = (name, CURRENT_REFERENCE)
            if key not in self.sessions:
                self.sessions[key] = Session(self.root, self.root / "laps" / name, CURRENT_REFERENCE)
            return self.sessions[key]

    def fastest_lap(self, sessions: list[Session]) -> tuple[Session, str]:
        best = []
        for se in sessions:
            if getattr(se, "_normal", None) is None:
                se._normal = cs.normal_laps(se.folder, se.length())
            best += [(t, i, k) for i, k, t in ((sessions.index(se), k, t) for k, t in se._normal.items())]
        if not best:
            raise ValueError("No clean lap in this session yet.")
        _, i, k = min(best)
        return sessions[i], k

    def case_setup(self, q: dict) -> dict:
        """The chosen comparison: corners from the newest chosen session, your run in each, and the outside lap."""
        g = next((e for e in self.case_groups() if e["group"] == q.get("group")), None)
        if g is None:
            raise ValueError("Pick a track first.")
        names = [n for n in g["sessions"] if q.get("session", "all") in ("all", n)]
        if not names:
            raise ValueError("That session isn't there anymore.")
        if q.get("ref") not in [r["id"] for r in g["refs"]]:
            raise ValueError("Pick a lap to compare with.")
        sessions = [self.own_session(n) for n in names]
        base = sessions[0]
        ref, source, ref_time = cs.load_reference(self.root, q["ref"], base.length())
        corners = cs.corner_list(base.corners)
        runs = []                                   # per corner: (session, lap id)
        if q.get("mode") == "lap":
            runs = [self.fastest_lap(sessions)] * len(corners)
        else:
            for _, c in corners:                    # each session's own fastest run here, then the fastest of those
                mid, cand = (c["start_m"] + c["end_m"]) / 2, []
                for se in sessions:
                    # by place first: sessions from before a track's numbers were checked use other names
                    hit = next((x for _, x in cs.corner_list(se.corners) if x["start_m"] <= mid < x["end_m"]), None) or \
                        next((x for _, x in cs.corner_list(se.corners) if x["name"] == c["name"]), None)
                    if hit:
                        cand.append((cs.corner_time(se.lap(hit["ref_lap"]), c), se, hit["ref_lap"]))
                _, se, lap = min(cand, key=lambda x: x[0])
                runs.append((se, lap))
        return {"base": base, "corners": corners, "runs": runs, "ref": ref, "source": source, "ref_time": ref_time, "n_laps": sum(len(list(se.folder.glob("*_lap*.csv"))) for se in sessions)}

    def case(self, q: dict) -> dict:
        """One row per corner: your time, theirs, and what you did differently."""
        k = self.case_setup(q)
        rows = []
        for (cx, c), (se, lap_id) in zip(k["corners"], k["runs"]):
            run = se.lap(lap_id)
            mine, theirs = cs.corner_time(run, c), cs.corner_time(k["ref"], c)
            run_c, ref_c = segment(run, c["start_m"], c["end_m"]), segment(k["ref"], c["start_m"], c["end_m"])
            feats = {f["key"]: f for f in feature_table(run_c, ref_c, cs.line_row(run_c, ref_c), k["base"].usual(c),
                                                        None, k["source"], (c["start_m"], c["end_m"]))}
            say = [feats[x]["says"] for x in cs.SAY if x in feats and feats[x]["clear"]]
            rows.append({"corner": c["name"], "session": se.folder.name, "lap_no": lap_number(lap_id), "you_s": mine, "ref_s": theirs,
                         "gap_s": mine - theirs, "too_close": too_close(k["source"], mine - theirs), "says": say[:3]})
        out = {"rows": rows, "n_laps": k["n_laps"], "turns_confirmed": k["base"].corners.get("turns_confirmed", True), "source": {x: k["source"].get(x, "") for x in ("source", "name", "car", "every_m")},
               "you_s": sum(r["you_s"] for r in rows), "ref_s": sum(r["ref_s"] for r in rows)}
        first = k["corners"][0][1]["start_m"]
        if q.get("mode") == "lap":                  # the stretch before the first corner, so the gaps add up to the lap
            run = k["runs"][0][0].lap(k["runs"][0][1])
            out["start"] = {"you_s": segment_time(run, 0, first), "ref_s": segment_time(k["ref"], 0, first)}
            se, lap_id = k["runs"][0]                # lap and sector times to the line, as iRacing shows them
            length, starts = k["base"].length(), cs.track_info(k["base"].folder)[1]
            out["you_s"], out["ref_s"] = se._normal[lap_id], k["ref_time"]
            mine = cs.sector_times(load_lap(se.folder / f"{lap_id}.csv"), starts, length)
            theirs = cs.sector_times(load_lap(self.root / q["ref"]), starts, length)
            out["sectors"] = [{"you_s": a, "ref_s": b} for a, b in zip(mine, theirs)]
        else:                                       # best runs from many laps are no lap you drove: no total
            del out["you_s"], out["ref_s"]
        if k["source"]["source"] == "video":
            out["time_ci"] = TOO_CLOSE_X * time_error(k["source"])
            out["score"] = video_score(k["source"], [c for _, c in k["corners"]])
        return out

    def case_item(self, q: dict) -> dict:
        """One corner of the comparison, in the shape the label screen draws."""
        k = self.case_setup(q)
        i = max(0, min(int(q.get("i", 0)), len(k["corners"]) - 1))
        (cx, c), (se, lap_id) = k["corners"][i], k["runs"][i]
        base, ref, source, run = k["base"], k["ref"], k["source"], se.lap(lap_id)
        a, b = cx["start_m"] - MARGIN_M, cx["end_m"] + MARGIN_M
        run_c, ref_c = segment(run, c["start_m"], c["end_m"]), segment(ref, c["start_m"], c["end_m"])
        delta = cs.corner_time(run, c) - cs.corner_time(ref, c)
        return {"case": True, "i": i, "n": len(k["corners"]), "names": [x["name"] for _, x in k["corners"]],
                "info": {"corner": c["name"], "complex": cx["name"], "lap_no": lap_number(lap_id), "session": se.folder.name,
                         "corner_delta_s": round(delta, 3), "reference": "external:external", "ref_source": ref_info(source, c, delta, a, b),
                         "you_s": cs.corner_time(run, c), "ref_s": cs.corner_time(ref, c)},
                "corner": {"start_m": c["start_m"], "end_m": c["end_m"]},
                "complex_span": {"start_m": cx["start_m"], "end_m": cx["end_m"]},
                "traces": traces(run, ref, a, b), "track": base.outline(run),
                "features": feature_table(run_c, ref_c, cs.line_row(run_c, ref_c), base.usual(c), base.grip(c["name"]), source,
                                          (c["start_m"], c["end_m"])),
                "phases": time_phases(run_c, ref_c, corner_features(ref_c))}

    def add_reference(self, group: str, filename: str, text: str) -> dict:
        g = next((e for e in self.case_groups() if e["group"] == group), None)
        if g is None:
            raise ValueError("Pick a track first.")
        se = self.own_session(g["sessions"][0])
        out = cs.add_garage61(self.root, cs.group_of(g["sessions"][0]), filename, text, se.lap(cs.corner_list(se.corners)[0][1]["ref_lap"]))
        if out["id"] not in [r["id"] for r in dp.comparable_outside(self.root, g["sessions"])]:
            out["msg"] += " It counts for this iRacing season, so it isn't shown with these older laps."
        return out

    # ---- my lines: every run through a corner vs your absolute fastest (read-only, nothing is saved)
    def line_groups(self, sheetless: bool = False) -> list[dict]:
        """Every track, car and iRacing season with corners known, most recently driven first. A session needs no label
        sheet of its own: the newest one with a sheet gives the corners, from another season if need be (only where a corner
        starts and ends, never times). sheetless: also those with no sheet at all (base None)."""
        groups: dict[str, list[str]] = {}
        for p in (self.root / "laps").glob("*/"):
            if ls.lap_files(p):
                groups.setdefault(dp.comparable_group(p.name), []).append(p.name)
        out = []
        for g, ss in groups.items():
            ss.sort(key=cs.driven_at, reverse=True)
            same = [n for k, v in groups.items() if k != g and cs.group_of(v[0]) == cs.group_of(ss[0]) for n in v]
            base = next((n for n in [*ss, *sorted(same, key=cs.driven_at, reverse=True)] if corners_for(self.root, n, CURRENT_REFERENCE)), None)
            if base or sheetless:
                out.append({"group": g, "sessions": ss, "base": base})
        return sorted(out, key=lambda e: cs.driven_at(e["sessions"][0]), reverse=True)

    def _studies(self, names: list[str], base: Session, group: list[str]) -> list[tuple[dict, dict, dict]]:
        """(section, corner, study) for every corner with a run, kept until a lap file changes."""
        for n in set(self.stretches) - set(names):              # one choice of laps in memory at a time
            del self.stretches[n]
        for n in names:
            folder = self.root / "laps" / n
            sig = ls.signature(folder)
            if self.stretches.get(n, (None,))[0] != sig:
                self.stretches[n] = (sig, [{**s, "session": n} for s in ls.load_stretches(folder)])
        corners = []
        for cx, c in cs.corner_list(base.corners):              # the same finish whichever of the track's sessions you pick
            end = ls.focus_finish([self.root / "laps" / n for n in group], c)
            corners.append(({**cx, "end_m": end}, {**c, "end_m": end, "focus_finish": True}) if end else (cx, c))
        key = (base.folder.name, tuple(c["end_m"] for _, c in corners), tuple((n, self.stretches[n][0]) for n in names))
        if key not in self.studies:
            stretches = [s for n in names for s in self.stretches[n][1]]
            measure = lambda seg, ff: {**corner_features(seg), **extra_features(seg, ff)}
            found = [(cx, c, ls.study(stretches, c, measure, time_phases)) for cx, c in corners]
            self.studies = {key: [x for x in found if x[2]]}
        return self.studies[key]

    def lines(self, q: dict) -> dict:
        """One corner: all your runs, what the fastest did differently, and one picked run against it in the
        shape the label screen draws."""
        g = next((e for e in self.line_groups() if e["group"] == q.get("group")), None)
        if g is None:
            raise ValueError("Pick a track first.")
        names = [n for n in g["sessions"] if q.get("session", "all") in ("all", n)]
        if not names:
            raise ValueError("That session isn't there anymore.")
        base = self.own_session(next((n for n in names if corners_for(self.root, n, CURRENT_REFERENCE)), g["base"]))
        with self.lines_lock:
            found = self._studies(names, base, g["sessions"])
        if not found:
            raise ValueError("No clean run through a whole corner here yet.")
        main = lambda st: st["compare"][st["k"]]
        gain = lambda st: main(st)["usual_s"] - main(st)["target_s"] if main(st) else None
        confirmed = base.corners.get("turns_confirmed", True)
        names_of = [c["name"] for _, c, _ in found]
        newest = self.root / "laps" / names[0]
        if "turns_confirmed" not in base.corners and iracing_turns(newest) is not None:   # new laps on an older session's corners
            names_of, confirmed = display_names(newest, [c for _, c, _ in found], base.length())
        shown = {c["name"]: n for (_, c, _), n in zip(found, names_of)}
        i = next((n for n, x in enumerate(names_of) if x == q.get("corner")), None)
        if i is None:                                            # start where repeating your best is worth most
            i = max(range(len(found)), key=lambda n: gain(found[n][2]) or 0)
        cx, c, st = found[i]
        runs, best = st["runs"], st["best"]
        pick = next((r for r in runs if r["id"] == q.get("run") and r["session"] == q.get("run_session") and r is not best), None)
        typical = pick is None
        if typical:                                              # closest to your usual time, with a line if possible
            pool = [r for r in runs if not r["kind"] and r is not best] or [r for r in runs if r is not best] or [best]
            mid = main(st)["usual_s"] if main(st) else best["time_s"]
            pick = min(pool, key=lambda r: (not r["line"], abs(r["time_s"] - mid)))
        a, b = cx["start_m"] - MARGIN_M, cx["end_m"] + MARGIN_M
        tr = traces(pick["grid"], best["grid"], a, b)
        at = int(np.argmin(np.abs(np.array(tr["dist"]) - c["start_m"])))
        tr["gap"] = [round(x - tr["gap"][at], 3) for x in tr["gap"]]        # zero at the corner, whatever came before
        both = pick["line"] and best["line"]
        if not both:                                             # a line with GPS jumps is worse than none
            tr["line"] = None
            for who, r in (("run", pick), ("ref", best)):
                if not r["line"]:
                    tr[who].pop("lat", None)
                    tr[who].pop("lon", None)
        grid = np.array(tr["dist"], dtype=float)

        def chart(r: dict) -> dict:
            """This run's charts and its time gap to the fastest, zero at the corner; None where it wasn't recorded."""
            lap, d = r["grid"], r["grid"]["dist"].values
            gap = np.interp(grid, d, lap["t"].values) - np.interp(grid, best["grid"]["dist"].values, best["grid"]["t"].values)
            tr = {**sampled(lap, grid, ["speed", "throttle", "brake", "steer", "yaw_rate", "gear"]), "gap": [round(float(x), 3) for x in gap - gap[at]]}
            inside = (grid >= d[0]) & (grid <= d[-1])
            return tr if inside.all() else {k: [x if ok else None for x, ok in zip(v, inside)] for k, v in tr.items()}

        def about(r: dict) -> dict:
            number = r["lap"].rsplit("_try" if "_try" in r["lap"] else "_lap", 1)[-1].lstrip("0") or "0"
            other = r["line"] and best["line"] and r is not best
            return {**{k: r[k] for k in ("id", "session", "time_s", "kind", "line", "off", "way")},
                    "name": ("try " if "_try" in r["lap"] else "lap ") + number, "reset": r["try"], "best": r is best, "picked": r is pick,
                    "parts_s": r.get("parts_s", []), "side": ls.sideways(r["grid"], best["grid"], grid) if other else None,
                    "tr": chart(r) if not r["kind"] and r is not best else None}

        track = base.outline(base.lap(cs.corner_list(base.corners)[0][1]["ref_lap"]))
        compared = {k: cmp and {**cmp, "inputs": [{**x, "label": FEATURES[x["key"]][0]} for x in cmp["inputs"]]} for k, cmp in st["compare"].items()}
        return {"lines": True, "i": i, "n": len(found), "names": names_of, "turns_confirmed": confirmed, "gains": [gain(s) for _, _, s in found],
                "info": {"corner": names_of[i], "session": pick["session"], "corner_delta_s": pick["time_s"] - best["time_s"],
                         "reference": CURRENT_REFERENCE},
                "corner": {"start_m": c["start_m"], "end_m": c["end_m"], "focus_finish": c.get("focus_finish", False)},
                "complex_span": {"start_m": cx["start_m"], "end_m": cx["end_m"]},
                "traces": tr,
                "track": track and {**track, "corners": [{**x, "name": shown.get(x["name"], x["name"])} for x in track["corners"]]},
                "features": feature_table(pick["seg"], best["seg"], cs.line_row(pick["seg"], best["seg"]) if both else pd.Series(dtype=float), {}),
                "phases": [],
                "study": {"runs": [about(r) for r in runs], "typical": typical, "n_sessions": len(names), "min_runs": ls.MIN_RUNS,
                          "best_s": best["time_s"], "compare": compared, "vals": {k: [_clean(r["f"].get(k)) for r in runs] for k in ls.DO},
                          **{k: st[k] for k in ("k", "gaps", "split", "part_names")}}}

    # ---- driver profile: habits across every track and car (read-only for the sheets, driver_profile.py)
    def profile(self, first: str = "", last: str = "") -> dict:
        def corners_of(name: str, g: dict) -> tuple[list[dict], float]:
            if g["base"] is None:                          # no label sheet for this track and car yet
                most = max(g["sessions"], key=lambda n: (len(ls.lap_files(self.root / "laps" / n)), n))
                key = (most, ls.signature(self.root / "laps" / most))
                if key not in self.found_corners:
                    self.found_corners[key] = dp.find_corners(self.root / "laps" / most)
                return self.found_corners[key]
            own = corners_for(self.root, name, CURRENT_REFERENCE) is not None
            base = self.own_session(name if own else g["base"])
            corners, length = [c for _, c in cs.corner_list(base.corners)], base.length()
            names = [c["name"] for c in corners] if own else display_names(self.root / "laps" / name, corners, length)[0]
            return [{"name": n, "start_m": c["start_m"], "end_m": c["end_m"]} for n, c in zip(names, corners)], length

        def outside(g: dict) -> list[tuple]:
            laps = []
            for r in dp.comparable_outside(self.root, g["sessions"]) if g["base"] else []:
                if not r["stitched"]:                       # one real lap, the fastest
                    base = self.own_session(g["base"])
                    lap, _, t = cs.load_reference(self.root, r["id"], base.length())
                    laps.append((t, lap, [c for _, c in cs.corner_list(base.corners)], r["name"]))
            return [min(laps, key=lambda x: x[0])[1:]] if laps else []

        with self.profile_lock:
            return dp.build(self.root, self.line_groups(sheetless=True), corners_of, outside, self.first_labels(), self.sheet_runs(), first, last)

    def sheet_runs(self) -> set[str]:
        """Every run in any label sheet, as '<lap>|<corner>'."""
        out: set[str] = set()
        for p in label_sheets(self.root):
            try:
                out |= {run_of(str(i)) for i in self.sheet(p.relative_to(self.root).as_posix()).df["item_id"]}
            except Exception:  # noqa: BLE001   a broken sheet shows up on the home page
                continue
        return out

    def first_labels(self) -> list[tuple[str, str]]:
        """Your own first-pass (cause, direction), each run once however many sheets it sits in; no blind, pro or tiny-loss labels."""
        runs: dict[str, tuple[str, str]] = {}
        for p in label_sheets(self.root):
            if is_blind(p) or round_of(p) == 3 or is_pro_sheet(p):
                continue
            try:
                sh = self.sheet(p.relative_to(self.root).as_posix())
                for _, r in sh.df.iterrows():
                    lab = sh.labels_of(r)
                    if lab.get("cause_1") and lab["cause_1"] != "no_meaningful_loss" and not lab.get("invalid_reason"):
                        runs.setdefault(run_of(str(r["item_id"])), (lab["cause_1"], lab.get("direction", "")))
            except Exception:  # noqa: BLE001   a broken sheet shows up on the home page
                continue
        return list(runs.values())

    # ---- after labeling
    def make_relabel(self, rel: str) -> dict:
        p = self.path_of(rel)
        out = blind_of(p)
        if out.exists():
            return {"msg": "Blind relabel sheet already exists."}
        r = subprocess.run([sys.executable, str(APP / "make_blind_relabel.py"), str(p), "--out", str(out)],
                           capture_output=True, text=True)
        return {"msg": (r.stdout + r.stderr).strip()}

    def make_third(self, rel: str) -> dict:
        msg = make_third(self.path_of(rel))
        return {"msg": msg}

    def check(self, rel: str) -> dict:
        p = self.path_of(rel)
        blind = blind_of(p)
        r = subprocess.run([sys.executable, str(APP / "pilot_pass_fail.py"), str(p), str(blind)],
                           capture_output=True, text=True)
        msg = (r.stdout + r.stderr).strip()
        if third_of(p).exists():        # final labels: 2 of 3; the score above stays rounds 1 vs 2
            r = subprocess.run([sys.executable, str(APP / "final_labels.py"), str(p)], capture_output=True, text=True)
            msg += "\n\n" + (r.stdout + r.stderr).strip()
        return {"msg": msg}

    def rebuild(self, rel: str) -> dict:
        """Sessions built before the labeling screen have no corners file: rebuild their
        sheets (only sessions whose own sheet has no labels yet)."""
        msgs = []
        for name in self.missing(self.sheet(rel)):
            laps = self.root / "laps" / name
            own = sorted([*(self.root / "pilot" / name).glob("*_label_*.csv"), *(self.root / "pilot" / name).glob("*_label_*.xlsx")])
            if not laps.exists():
                msgs.append(f"{name}: no laps folder.")
                continue
            if any(Sheet(p).done() for p in own if not is_blind(p)):
                msgs.append(f"{name}: its own sheet has labels, so it was not rebuilt.")
                continue
            r = subprocess.run([sys.executable, str(APP / "make_label_sheets.py"), str(laps)],
                               capture_output=True, text=True, cwd=self.root)
            msgs.append(f"{name}: " + ("rebuilt." if r.returncode == 0 else "failed: " + (r.stderr or r.stdout).strip()[-300:]))
        with self.lock:
            self.sheets.pop(rel, None)
            self.sessions.clear()
        return {"msg": "\n".join(msgs) or "Nothing to rebuild."}


LAST_OPENED: dict[str, str] = {}


def jump_replay(spec: str, replay_file: str = "") -> str:
    try:
        session_num, seconds = spec.split()
        from jump_to_replay import jump
        msg = jump(int(session_num), float(seconds), replay_file, LAST_OPENED.get("rpy"))
        if replay_file and "another session" not in msg and not msg.startswith("Open this"):
            LAST_OPENED["rpy"] = replay_file
        return msg
    except Exception as e:  # noqa: BLE001
        return f"Couldn't jump the replay: {e}"


def make_handler(state: State):
    page = (APP / "label_app.html").read_text(encoding="utf-8")

    class H(BaseHTTPRequestHandler):
        def log_message(self, *a):   # keep the window quiet
            pass

        def _send(self, code: int, body: bytes, ctype: str) -> None:
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def _json(self, obj, code: int = 200) -> None:
            self._send(code, json.dumps(obj, default=_clean).encode(), "application/json")

        def do_GET(self):
            u = urlparse(self.path)
            q = {k: v[0] for k, v in parse_qs(u.query).items()}
            try:
                if u.path == "/":
                    cfg = {"labels": LABELS, "directions": DIRECTIONS, "dir_by_cause": DIRECTIONS_BY_CAUSE,
                           "rubric": RUBRIC_VERSION,
                           "invalid_reasons": INVALID_REASONS, "golden_targets": load_targets()["targets"],
                           "coach_scores": load_coach_scores()}
                    self._send(200, page.replace("/*CONFIG*/{}", json.dumps(cfg)).encode(), "text/html; charset=utf-8")
                elif u.path == "/api/home":
                    self._json(state.home())
                elif u.path == "/api/examples":
                    self._json(state.examples())
                elif u.path == "/api/cases":
                    self._json({"groups": state.case_groups()})
                elif u.path == "/api/case":
                    self._json(state.case(q))
                elif u.path == "/api/case_item":
                    self._json(state.case_item(q))
                elif u.path == "/api/line_groups":
                    self._json({"groups": state.line_groups()})
                elif u.path == "/api/profile":
                    self._json(state.profile(q.get("from", ""), q.get("to", "")))
                elif u.path == "/api/lines":
                    self._json(state.lines(q))
                elif u.path == "/api/item":
                    self._json(state.item(q["sheet"], int(q.get("i", 0))))
                else:
                    self._send(404, b"not found", "text/plain")
            except Exception as e:  # noqa: BLE001
                self._json({"error": str(e)}, 500)

        def do_POST(self):
            u = urlparse(self.path)
            try:
                body = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))) or b"{}")
                if u.path == "/api/save":
                    self._json(state.save(body["sheet"], body["item_id"], body["labels"]))
                elif u.path == "/api/example_pick":
                    self._json(er.save_pick(state.root, body["item_id"], body["pick"], body.get("reason", "")))
                elif u.path == "/api/add_ref":
                    self._json(state.add_reference(body["group"], body["name"], body["text"]))
                elif u.path == "/api/ungold":
                    self._json(state.ungold(body["sheet"], body["item_id"]))
                elif u.path == "/api/replay":
                    self._json({"msg": jump_replay(body.get("replay", ""), body.get("replay_file", ""))})
                elif u.path == "/api/relabel":
                    self._json(state.make_relabel(body["sheet"]))
                elif u.path == "/api/third":
                    self._json(state.make_third(body["sheet"]))
                elif u.path == "/api/check":
                    self._json(state.check(body["sheet"]))
                elif u.path == "/api/rebuild":
                    self._json(state.rebuild(body["sheet"]))
                else:
                    self._send(404, b"not found", "text/plain")
            except Exception as e:  # noqa: BLE001
                self._json({"error": str(e)}, 400)

    return H


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--root", type=Path, help="folder that holds laps and pilot (default: this app's folder)")
    ap.add_argument("--port", type=int, default=PORT)
    ap.add_argument("--no-browser", action="store_true")
    args = ap.parse_args()
    state = State(root_dir(args.root))
    server = ThreadingHTTPServer(("127.0.0.1", args.port), make_handler(state))
    url = f"http://localhost:{args.port}/"
    print(f"Labeling screen: {url}  (close this window to stop)")
    if not args.no_browser:
        threading.Timer(0.5, lambda: webbrowser.open(url)).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
