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

from excel_sheet import DIRECTIONS, DIRECTIONS_BY_CAUSE, INVALID_REASONS, LABEL_COLS, LABELS, RUBRIC_VERSION, read_sheet  # noqa: E402
from lap_tools import corner_features, load_lap, resample_by_distance, segment  # noqa: E402

PORT = 8765
MARGIN_M = 60          # traces show a little before and after the complex
STEP_M = 2             # trace resolution sent to the page (meters)
RELABEL_WAIT_DAYS = 3
CURRENT_REFERENCE = "corner_best"   # make_label_sheets.py's default; sheets built another way are "old setup"  # blind relabel works best a few days after the first pass

# Plain names for the input features, in the order a driver meets them.
FEATURES = {
    "brake_on_m": ("Brake point", "m"), "peak_brake": ("Peak brake", ""), "brake_build_m": ("Brake build", "m"),
    "brake_release_m": ("Trail release length", "m"), "brake_off_m": ("Brake fully off", "m"),
    "entry_kmh": ("Entry speed", "km/h"), "min_kmh": ("Min speed", "km/h"), "apex_m": ("Min-speed point", "m"),
    "steer_peak_deg": ("Peak steering", "deg"), "steer_per_g_apex": ("Steering per g at apex", "deg/g"),
    "steer_corrections": ("Steering corrections", ""), "yaw_peak_dps": ("Peak yaw rate", "deg/s"),
    "peak_lat_g": ("Peak lateral g", "g"), "coast_m": ("Coasting", "m"), "lift_m": ("Lift length", "m"),
    "min_throttle": ("Lowest throttle", ""), "throttle_on_m": ("Throttle pickup", "m"),
    "full_throttle_m": ("Full throttle", "m"), "throttle_lift": ("Lift after pickup", ""),
    "gear_apex": ("Gear at apex", ""), "upshift_m": ("First upshift", "m"), "exit_kmh": ("Exit speed", "km/h"),
    "line_entry_m": ("Line at entry", "m"), "line_apex_m": ("Line at apex", "m"),
    "line_exit_m": ("Line at exit", "m"), "line_max_m": ("Biggest line gap", "m"),
}


# ---------------------------------------------------------------- finding sheets

def root_dir(args_root: Path | None) -> Path:
    return (args_root or APP.parent).resolve()


def label_sheets(root: Path) -> list[Path]:
    """First-pass label sheets and blind relabel sheets under pilot\\."""
    out = []
    for p in sorted([*(root / "pilot").glob("*/*.csv"), *(root / "pilot").glob("*/*.xlsx")]):
        if p.name.startswith("~$"):
            continue   # Excel's lock file
        if "_label_" in p.stem or p.stem.endswith("_blind_relabel"):
            out.append(p)
    return out


def is_blind(sheet: Path) -> bool:
    return sheet.stem.endswith("_blind_relabel")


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
        self.corners = json.loads(cf.read_text())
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

    def spread(self, corner: str) -> dict:
        return (self.corners.get("spread") or {}).get(corner, {})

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


def traces(run: pd.DataFrame, ref: pd.DataFrame, a: float, b: float) -> dict:
    grid = np.arange(math.ceil(max(a, run["dist"].iloc[0], ref["dist"].iloc[0])),
                     math.floor(min(b, run["dist"].iloc[-1], ref["dist"].iloc[-1])) + 1, STEP_M)
    out = {"dist": grid.tolist()}
    for name, lap in (("run", run), ("ref", ref)):
        d = lap["dist"].values
        tr = {}
        for col in ["speed", "throttle", "brake", "steer", "yaw_rate", "gear", "lat", "lon"]:
            v = lap[col].values
            if np.isnan(v).all():
                continue
            if col == "gear":
                idx = np.clip(np.searchsorted(d, grid, side="right") - 1, 0, len(d) - 1)
                tr[col] = [int(x) for x in v[idx]]
            else:
                y = np.interp(grid, d, v)
                nd = 7 if col in ("lat", "lon") else 3
                tr[col] = [None if math.isnan(x) else round(float(x), nd) for x in y]
        out[name] = tr
    t_run = np.interp(grid, run["dist"].values, run["t"].values)
    t_ref = np.interp(grid, ref["dist"].values, ref["t"].values)
    gap = (t_run - t_ref)
    out["gap"] = [round(float(x), 3) for x in gap - gap[0]]
    return out


def feature_table(run_seg: pd.DataFrame, ref_seg: pd.DataFrame, row: pd.Series, spread: dict) -> list[dict]:
    rf, ff = corner_features(run_seg), corner_features(ref_seg)
    rows = []
    for k, (label, unit) in FEATURES.items():
        if k.startswith("line_"):
            d = _clean(row.get(f"d_{k}"))
            run_v = ref_v = None
        else:
            run_v, ref_v = _clean(rf.get(k)), _clean(ff.get(k))
            d = None if run_v is None or ref_v is None else round(run_v - ref_v, 3)
        if d is None:
            continue
        normal = _clean(spread.get(k)) if spread else None
        clear = normal is not None and abs(d) > max(normal, 1e-9)
        rows.append({"key": k, "label": label, "unit": unit, "run": run_v, "ref": ref_v, "diff": d,
                     "normal": normal, "clear": bool(clear),
                     "score": abs(d) / normal if normal else 0.0})
    return rows


# ---------------------------------------------------------------- the app

class State:
    def __init__(self, root: Path):
        self.root = root
        self.sheets: dict[str, Sheet] = {}
        self.sessions: dict[tuple[str, str], Session] = {}
        self.lap_folders: dict[str, Path] = {}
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
                missing = self.missing(sh)
            except Exception as e:  # noqa: BLE001
                items.append({"sheet": rel, "error": f"Can't read: {e}"})
                continue
            blind = is_blind(p)
            refs = sh.df["reference"].astype(str).str.split(":").str[0] if "reference" in sh.df else pd.Series(["best_lap"])
            ref_kind = refs.mode().iloc[0] if len(refs) else "best_lap"
            sessions = sorted({str(x).rsplit("_lap", 1)[0] for x in sh.df["lap"]})
            entry = {"sheet": rel, "session": p.parent.name, "name": p.stem, "blind": blind,
                     "n": n, "done": done, "ready": not missing, "missing": missing, "pending": sh.pending,
                     "mixed": len(sessions) > 1, "n_sessions": len(sessions), "ref_kind": ref_kind,
                     "mtime": p.stat().st_mtime, "old": ref_kind != CURRENT_REFERENCE}
            if not blind:
                bp = blind_of(p)
                entry["has_blind"] = bp.exists()
                last = max((v.get("saved_at", "") for v in sh.saved.values()), default="")
                entry["relabel_from"] = ((datetime.fromisoformat(last) + timedelta(days=RELABEL_WAIT_DAYS))
                                         .strftime("%a %d %b") if last else "")
            items.append(entry)
        return {"sheets": self._current(items), "rubric": RUBRIC_VERSION}

    @staticmethod
    def _current(items: list[dict]) -> list[dict]:
        """One sheet per session: the newest one built the current way. Older sheets
        stay listed (tagged old setup) only if they hold labels; leftovers are hidden."""
        firsts = [e for e in items if "error" not in e and not e["blind"]]
        keep = set()
        for folder in {e["session"] for e in firsts}:
            mine = [e for e in firsts if e["session"] == folder]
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
            parent = e["sheet"].replace("_blind_relabel", "") if e["blind"] else e["sheet"]
            if parent in keep:
                if e["blind"]:
                    e["old"] = next((f["old"] for f in firsts if f["sheet"] == parent), False)
                out.append(e)
        out.sort(key=lambda e: (e["old"], not e["mixed"], e["session"], e["blind"]))   # current first, the mixed set on top
        return out

    # ---- one item
    def item(self, rel: str, i: int) -> dict:
        sh = self.sheet(rel)
        i = max(0, min(i, len(sh.df) - 1))
        row = sh.df.iloc[i]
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
        info["lap_no"] = str(row["lap"]).rsplit("_lap", 1)[-1].lstrip("0") or "0"
        info["ref_lap_no"] = ref_id.rsplit("_lap", 1)[-1].lstrip("0") if "_lap" in ref_id else ref_id
        info["session"] = se.folder.name
        info["replay_file"] = se.replay_file
        staged = row.get("experiment_cause")
        staged = "" if staged is None or (isinstance(staged, float) and math.isnan(staged)) else str(staged)
        labels = sh.labels_of(row)
        corner_nums = set(str(row["corner"]).replace("-", " ").split())
        note = next((v for k, v in se.notes.items() if k.split(" ")[0] == row["complex"]
                     or corner_nums & set(k.replace("(", " ").replace(")", " ").replace("-", " ").split())), "")
        spread = se.spread(row["corner"]) or (sh.spread.get(row["corner"], {}) if sh.df["lap"].map(
            lambda x: str(x).rsplit("_lap", 1)[0]).nunique() == 1 else {})
        return {
            "i": i, "n": len(sh.df), "done": sh.done(), "blind": is_blind(sh.path),
            "info": info, "labels": labels, "pending": sh.pending,
            # what you were asked to stage: shown only after the item is labeled, so it can't bias you
            "staged": staged if labels.get("cause_1") or labels.get("invalid_reason") else ("hidden" if staged else ""),
            "corner": {"start_m": c["start_m"], "end_m": c["end_m"]},
            "complex_span": {"start_m": cx["start_m"], "end_m": cx["end_m"]},
            "traces": traces(run, ref, a, b),
            "track": se.outline(ref),
            "features": feature_table(segment(run, c["start_m"], c["end_m"]), segment(ref, c["start_m"], c["end_m"]),
                                      row, spread),
            "note": note,
            "status": [sh.is_done(r) for _, r in sh.df.iterrows()],
        }

    def save(self, rel: str, item_id: str, labels: dict) -> dict:
        if labels.get("invalid_reason"):
            labels = {"invalid_reason": labels["invalid_reason"], "notes": labels.get("notes", "")}
        elif labels.get("cause_1") not in LABELS:
            raise ValueError("Pick a cause first.")
        return self.sheet(rel).save(item_id, labels)

    # ---- after labeling
    def make_relabel(self, rel: str) -> dict:
        p = self.path_of(rel)
        out = blind_of(p)
        if out.exists():
            return {"msg": "Blind relabel sheet already exists."}
        r = subprocess.run([sys.executable, str(APP / "make_blind_relabel.py"), str(p), "--out", str(out)],
                           capture_output=True, text=True)
        return {"msg": (r.stdout + r.stderr).strip()}

    def check(self, rel: str) -> dict:
        p = self.path_of(rel)
        blind = blind_of(p)
        r = subprocess.run([sys.executable, str(APP / "pilot_pass_fail.py"), str(p), str(blind)],
                           capture_output=True, text=True)
        return {"msg": (r.stdout + r.stderr).strip()}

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
                           "invalid_reasons": INVALID_REASONS}
                    self._send(200, page.replace("/*CONFIG*/{}", json.dumps(cfg)).encode(), "text/html; charset=utf-8")
                elif u.path == "/api/home":
                    self._json(state.home())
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
                elif u.path == "/api/replay":
                    self._json({"msg": jump_replay(body.get("replay", ""), body.get("replay_file", ""))})
                elif u.path == "/api/relabel":
                    self._json(state.make_relabel(body["sheet"]))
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
