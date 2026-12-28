"""Step 1 of importing your old laps from Garage 61: see what's there before importing anything.

    check_garage61.bat        (or: .venv\\Scripts\\python app\\check_garage61_history.py)

1. Lists your laps by track, car and day, and marks the days before your first aaira session.
2. Downloads two of your own laps (one old, one newer) to see how detailed their telemetry is.
3. Writes it all to raw\\garage61_history\\. Your laps and sheets are not touched.

Uses only Garage 61's documented API (garage61.net/developer). It needs a personal access token from
garage61.net/developer/applications. The token is asked for once and kept in your Windows user folder,
outside aaira, so it can't end up in GitHub. Run with --forget-token to delete it.
"""
from __future__ import annotations

import argparse
import getpass
import io
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

import numpy as np
import pandas as pd

from case_study import driven_at, garage61_lap

API = "https://garage61.net/api/v1"
TOKEN_FILE = Path(os.environ.get("LOCALAPPDATA") or Path.home() / ".config") / "aaira" / "garage61_token.txt"
LONGEST_WAIT_S = 300       # give up when Garage 61 asks for a longer pause than this
TRIES = 5
PAGE = 1000                # laps per request, the most the API allows
OURS_HZ = 60               # what our own logger records


class Garage61Error(Exception):
    """Something to tell the user in plain words. code: Garage 61's error number, if it gave one."""

    def __init__(self, text: str, code: int = 0):
        super().__init__(text)
        self.code = code


class Garage61:
    def __init__(self, token: str, base: str = API):
        self.token, self.base, self.pause_s = token, base, 0.0
        self.refused = False                               # did Garage 61 ever answer "too many requests"
        self.room = {}                                     # what its last answer said is left of our allowance

    def get(self, path: str, **params) -> bytes:
        url = f"{self.base}{path}" + (f"?{urllib.parse.urlencode(params, safe=',')}" if params else "")
        for _ in range(TRIES):
            self._wait()
            req = urllib.request.Request(url, headers={"User-Agent": "aaira"})
            req.add_unredirected_header("Authorization", f"Bearer {self.token}")     # never sent on to another site
            try:
                with urllib.request.urlopen(req, timeout=60) as r:
                    self.pause_s = _seconds(r.headers.get("Retry-After"))            # sent early, before we hit the limit
                    self.room = {k: r.headers.get(f"X-Ratelimit-{k}-Remaining", "") for k in ("Global", "Bucket")}
                    return r.read()
            except urllib.error.HTTPError as e:
                if e.code == 429:
                    self.refused = True
                    self.pause_s = _seconds(e.headers.get("Retry-After")) or 30.0
                    continue
                if e.code == 401:
                    raise Garage61Error("Garage 61 didn't accept the token. Run again with --forget-token, then paste a new one.") from e
                if e.code == 403:
                    raise Garage61Error("Garage 61 refused this. The driving_data permission may not be approved yet.") from e
                raise Garage61Error(f"Garage 61 answered with error {e.code} for {path}.", e.code) from e
            except (urllib.error.URLError, TimeoutError) as e:
                raise Garage61Error(f"Couldn't reach Garage 61: {getattr(e, 'reason', e)}") from e
        raise Garage61Error("Garage 61 keeps asking us to slow down. Try again later.")

    def json(self, path: str, **params) -> dict:
        return json.loads(self.get(path, **params))

    def my_laps(self, track: int, **more) -> list[dict]:
        """Every lap of yours on one track, not only the personal bests. more: other filters, like after="2026-10-01T00:00:00Z"."""
        laps: list[dict] = []
        while True:
            page = self.json("/laps", tracks=track, drivers="me", group="none", limit=PAGE, offset=len(laps), **more)
            laps += page["items"]
            if not page["items"] or len(laps) >= page["total"]:
                return laps

    def _wait(self) -> None:
        if self.pause_s > LONGEST_WAIT_S:
            raise Garage61Error(f"Garage 61 asks for a {self.pause_s / 60:.0f} minute pause. Try again after that.")
        if self.pause_s > 0:
            print(f"  Garage 61 asks for a short pause ({self.pause_s:.0f} s)...")
            time.sleep(self.pause_s + 0.5)
            self.pause_s = 0.0


def _seconds(value: str | None) -> float:
    try:
        return max(float(value or 0), 0.0)
    except ValueError:
        return 0.0


def read_token() -> str:
    if TOKEN_FILE.exists():
        return TOKEN_FILE.read_text(encoding="utf-8").strip()
    print("Paste your Garage 61 personal access token (right-click pastes; nothing shows), then press Enter.")
    print("It's on your application's page: https://garage61.net/developer/applications")
    token = getpass.getpass("Token: ").strip()
    if not token:
        raise Garage61Error("No token given.")
    return token


def save_token(token: str) -> None:
    TOKEN_FILE.parent.mkdir(parents=True, exist_ok=True)
    TOKEN_FILE.write_text(token, encoding="utf-8")


def from_garage61(folder: Path) -> bool:
    """Was this session imported from Garage 61, rather than recorded by our logger?"""
    p = folder / "lap_context.json"
    return p.exists() and '"from": "Garage 61"' in p.read_text(encoding="utf-8")


def our_days(root: Path) -> list[str]:
    """The dates of the sessions our logger recorded, oldest first."""
    return sorted({d.split("_")[0] for p in (root / "laps").glob("*/") if (d := driven_at(p.name)) and not from_garage61(p)})


def track_name(t: dict) -> str:
    return " ".join(x for x in (t.get("name"), t.get("variant")) if x)


def history(g: Garage61, first_day: str | None) -> pd.DataFrame:
    """One row per track, car and day. `new` = before your first aaira session, so surely not in aaira."""
    rows = g.json("/me/statistics").get("drivingStatistics") or []
    if not rows:
        raise Garage61Error("Garage 61 lists no driving for this account.")
    tracks = {t["id"]: track_name(t) for t in g.json("/tracks")["items"]}
    cars = {c["id"]: c["name"] for c in g.json("/cars")["items"]}
    df = pd.DataFrame(rows)
    df["day"] = df["day"].str[:10]
    df = df.groupby(["track", "car", "day"], as_index=False)[["lapsDriven", "cleanLapsDriven", "timeOnTrack"]].sum()
    df["track_name"] = df["track"].map(tracks).fillna("track " + df["track"].astype(str))
    df["car_name"] = df["car"].map(cars).fillna("car " + df["car"].astype(str))
    df["new"] = df["day"] < first_day if first_day else True
    return df.sort_values(["day", "track_name", "car_name"]).reset_index(drop=True)


def test_laps(laps: list[dict], first_day: str | None) -> list[dict]:
    """The oldest and the newest clean lap with telemetry from before your first aaira session."""
    ok = sorted((x for x in laps if x["clean"] and x["canViewTelemetry"] and (not first_day or x["startTime"][:10] < first_day)),
                key=lambda x: x["startTime"])
    return ok[:1] + ok[-1:] if len(ok) > 1 else ok


def file_name(lap: dict, driver: str) -> str:
    """Garage 61's own export name, which the Case study tab already reads."""
    ms = round(lap["lapTime"] * 1000)
    parts = ["Garage 61", driver, lap["car"]["name"], track_name(lap["track"]),
             f"{ms // 60000:02d}.{ms // 1000 % 60:02d}.{ms % 1000:03d}", str(lap["id"])]
    return " - ".join(re.sub(r'[<>:"/\\|?*]|\s-\s', " ", p).strip() for p in parts) + ".csv"


def detail(text: str, lap_s: float) -> dict:
    """How detailed one lap is, and whether the app can read it. The lap length isn't in the file, so it's
    estimated from speed: good enough for this check, not for an import."""
    raw = pd.read_csv(io.StringIO(text.lstrip("\ufeff")))
    raw.columns = [str(c).strip() for c in raw.columns]
    out = {"samples": len(raw), "hz": len(raw) / lap_s, "columns": list(raw.columns), "problem": ""}
    try:
        speed = pd.to_numeric(raw["Speed"], errors="coerce")
        mps = speed if speed.max() <= 130 else speed / 3.6
        lap = garage61_lap(text, float(mps.mean() * lap_s), lap_s)
        out["every_m"] = float(np.median(np.diff(lap["dist"])))
    except (ValueError, KeyError) as e:
        out["problem"] = str(e)
    return out


def report(df: pd.DataFrame, first_day: str | None, tests: list[tuple[dict, dict]]) -> str:
    new = df[df["new"]]
    lines = [f"Garage 61 has {df['lapsDriven'].sum():,} of your laps, {df['day'].min()} to {df['day'].max()}."]
    if first_day:
        lines.append(f"{new['lapsDriven'].sum():,} of them ({new['cleanLapsDriven'].sum():,} clean) are from before "
                     f"your first aaira session ({first_day}).")
    lines += ["", "Laps   Clean  Days  First       Last        Track, car", "-" * 78]
    by = new.groupby(["track_name", "car_name"]).agg(laps=("lapsDriven", "sum"), clean=("cleanLapsDriven", "sum"),
                                                    days=("day", "nunique"), first=("day", "min"), last=("day", "max"))
    for (track, car), r in by.sort_values("laps", ascending=False).iterrows():
        lines.append(f"{r.laps:<6} {r.clean:<6} {r.days:<5} {r['first']}  {r['last']}  {track}, {car}")
    lines += ["", "Test laps", "-" * 78]
    for lap, d in tests:
        lines.append(f"{lap['startTime'][:10]}  {track_name(lap['track'])}, {lap['car']['name']}")
        spacing = f", one every {d['every_m']:.1f} m" if "every_m" in d else ""
        lines.append(f"  {d['hz']:.1f} samples a second (ours: {OURS_HZ}){spacing}")
        lines.append("  The app can read it." if not d["problem"] else f"  The app can't read it: {d['problem']}")
        lines.append(f"  Columns: {', '.join(d['columns'])}")
    if not tests:
        lines.append("None: no clean lap with telemetry from before your first aaira session on your most driven tracks.")
    return "\n".join(lines) + "\n"


def run(root: Path, g: Garage61) -> str:
    me = g.json("/me")
    if "driving_data" not in (me.get("apiPermissions") or []):
        raise Garage61Error("The token works, but Garage 61 hasn't approved driving_data for your application yet.")
    first_day = next(iter(our_days(root)), None)
    print("Listing your history...")
    df = history(g, first_day)
    out = root / "raw" / "garage61_history"
    out.mkdir(parents=True, exist_ok=True)
    df.to_csv(out / "laps_by_track_car_day.csv", index=False)
    print("Downloading two test laps...")
    picked: list[dict] = []
    for track in df[df["new"]].groupby("track")["lapsDriven"].sum().nlargest(3).index:      # a quiet track may have none
        picked = test_laps(g.my_laps(int(track)), first_day)
        if picked:
            break
    driver = f"{me['firstName']} {me['lastName']}"
    tests = []
    for lap in picked:
        text = g.get(f"/laps/{urllib.parse.quote(str(lap['id']), safe='')}/csv").decode("utf-8-sig")
        (out / file_name(lap, driver)).write_text(text, encoding="utf-8", newline="")
        tests.append((lap, detail(text, lap["lapTime"])))
    text = report(df, first_day, tests)
    (out / "report.txt").write_text(text, encoding="utf-8")
    return text


def main() -> int:
    ap = argparse.ArgumentParser(description="See which old laps Garage 61 has, and how detailed they are.")
    ap.add_argument("--forget-token", action="store_true", help="delete the saved token")
    args = ap.parse_args()
    if args.forget_token:
        TOKEN_FILE.unlink(missing_ok=True)
        print("Token deleted from this PC.")
        return 0
    root = Path(__file__).resolve().parents[1]
    try:
        token = read_token()
        g = Garage61(token)
        g.json("/me")
        save_token(token)                # only once it works
        print("\n" + run(root, g))
        print(r"Saved in raw\garage61_history\report.txt")
        return 0
    except Garage61Error as e:
        print(f"\n{e}")
        return 1


if __name__ == "__main__":
    sys.exit(main())
