"""Step 2 of importing your old laps: bring them in from Garage 61, slowly, as normal sessions.

    import_garage61.bat       (or: .venv\\Scripts\\python app\\import_garage61_history.py)

Which laps (Albert, Dec 27): your own, from before your first aaira session, on driving days with 8+ usable clean
laps. Usable = Garage 61 calls it clean, it has telemetry, it isn't a race lap (traffic changes how you drive) and
it isn't one of the first 3 laps (warm-up, as in our logger). Only tracks in TRACKS are imported: Spa first.

From a long day it takes the 3 fastest laps plus random others, SAMPLE in all (Albert, Dec 27): the fastest show your
optimum, the random ones your usual driving. The fastest are a little over-represented, so lap_context.json says how
each lap was picked. Seasons are never mixed when laps are compared: see driver_profile.comparable_group.

Being a good guest matters more than speed. Laps are fetched one at a time with a pause in between, at most
DAILY_LAPS a day, and one "slow down" from Garage 61 ends the day. Every lap is fetched once and its original kept
in raw\\garage61_history\\originals, so nothing ever needs downloading again. Stop any time; run it again to go on.

A day appears in laps\\ only once all its laps are here, marked "from": "Garage 61" in lap_context.json. Nothing
you already have is changed.
"""
from __future__ import annotations

import gzip
import json
import random
import re
import shutil
import sys
import time
import urllib.parse
from datetime import date, datetime, timedelta
from pathlib import Path

import numpy as np

from case_study import full_lap_time, garage61_lap, gps_gap_m
from check_garage61_history import API, Garage61, Garage61Error, from_garage61, our_days, read_token, save_token, track_name
from lap_tools import load_lap

# Garage 61's track name -> iRacing's own id. A track needs one of your aaira sessions: it gives the exact lap length
# and sectors, and its GPS proves it's the same layout.
TRACKS = {"Circuit de Spa-Francorchamps Grand Prix Pits": "spa-2024-up"}
# Garage 61's car name -> the name our logger uses, where they differ
CARS = {"Chevrolet Corvette Z06 GT3.R": "corvette-gt3-r"}

MIN_LAPS = 8               # usable laps a day needs: the profile wants 8 runs of a corner in one session
WARM_LAPS = 3
FASTEST = 3
SAMPLE = 15                # laps taken from one driving day
BREAK_H = 3                # a pause this long starts a new driving day
RACE = 3                   # Garage 61's sessionType
PAUSE_S = 15               # between two laps, plus up to a third more at random
DAILY_LAPS = 200
SAME_TRACK_M = 15          # typical GPS distance to your own lap; more means another layout


class SlowDown(Exception):
    """Garage 61 asked us to slow down: done for today."""


class PoliteGarage61(Garage61):
    """Never retries a refusal, and never waits one out to carry on the same day."""

    def _wait(self) -> None:
        if self.refused:
            raise SlowDown
        super()._wait()                                    # short pauses Garage 61 suggests before any refusal


def slug(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")


def local_start(lap: dict) -> datetime:
    """When the lap started, in this PC's time zone, like our own session names."""
    return datetime.fromisoformat(lap["startTime"].replace("Z", "+00:00")).astimezone()


def usable(lap: dict) -> bool:
    return bool(lap["clean"] and lap["canViewTelemetry"] and lap["sessionType"] != RACE and lap["lapNumber"] > WARM_LAPS
                and not (lap["incomplete"] or lap["missing"] or lap["discontinuity"]))


def driving_days(laps: list[dict], track_id: str, first_day: str | None) -> dict[str, list[dict]]:
    """{session name: its laps in order} for every car and driving day worth importing."""
    out: dict[str, list[dict]] = {}
    by_car: dict[str, list[dict]] = {}
    for lap in sorted(laps, key=local_start):
        if usable(lap) and (not first_day or local_start(lap).date().isoformat() < first_day):
            by_car.setdefault(CARS.get(lap["car"]["name"], slug(lap["car"]["name"])), []).append(lap)
    for car, ls in by_car.items():
        days = [[ls[0]]]
        for a, b in zip(ls, ls[1:]):
            if local_start(b) - local_start(a) > timedelta(hours=BREAK_H):
                days.append([])
            days[-1].append(b)
        for d in days:
            if len(d) >= MIN_LAPS:
                out[f"{track_id}_{car}_{local_start(d[0]):%Y-%m-%d_%H%M}"] = d
    return dict(sorted(out.items(), key=lambda kv: local_start(kv[1][0]), reverse=True))     # newest first


def sample(session: str, laps: list[dict]) -> list[dict]:
    """The day's fastest laps plus random others, in driving order. The same pick every time, so a restart goes on."""
    fast = sorted(laps, key=lambda x: x["lapTime"])[:FASTEST]
    rest = [x for x in laps if x not in fast]
    picked = random.Random(session).sample(rest, min(SAMPLE - FASTEST, len(rest)))
    return [{**x, "picked": "fastest" if x in fast else "random"} for x in laps if x in fast or x in picked]


def own_track(root: Path, track_id: str) -> tuple[dict, Path]:
    """Lap length and sectors from one of your own sessions, and one of its laps to check the GPS against."""
    for folder in sorted((root / "laps").glob(f"{track_id}_*/"), reverse=True):
        if (folder / "sectors.json").exists() and not from_garage61(folder):
            files = sorted(folder.glob("*_lap*.csv"), key=lambda p: p.stat().st_size)
            if files:
                return json.loads((folder / "sectors.json").read_text(encoding="utf-8")), files[len(files) // 2]
    raise Garage61Error(f"No aaira session on {track_id} yet to check the track against.")


def original(root: Path, lap: dict) -> Path:
    return root / "raw" / "garage61_history" / "originals" / f"{slug(str(lap['id']))}.csv.gz"


def write_whole(path: Path, data: bytes) -> None:
    """All of the file or none of it, whenever you close the window."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".part")
    tmp.write_bytes(data)
    tmp.replace(path)


def build_session(root: Path, name: str, laps: list[dict], sectors: dict, mine) -> tuple[int, list[str]]:
    """Turn one day's originals into a normal session folder. Returns (laps written, why others were left out)."""
    tmp = root / "raw" / "garage61_history" / "building" / name
    shutil.rmtree(tmp, ignore_errors=True)
    tmp.mkdir(parents=True)
    context, problems, length = {}, [], float(sectors["track_length_m"])
    for lap in laps:
        text = gzip.decompress(original(root, lap).read_bytes()).decode("utf-8-sig")
        try:
            if not text:
                raise ValueError("Garage 61 doesn't have its telemetry anymore")
            df = garage61_lap(text, length, lap["lapTime"])
            gap = gps_gap_m(df, mine)
            if gap is None or gap > SAME_TRACK_M:
                raise ValueError("its GPS doesn't follow your own laps on this track")
            if abs(full_lap_time(df, length) - lap["lapTime"]) > 0.05:
                raise ValueError("its lap time doesn't match its telemetry")
        except ValueError as e:
            problems.append(f"lap {lap['lapNumber']}: {e}")
            continue
        stem = f"{name}_lap{len(context) + 1:02d}"
        df["t"] -= df["t"].iloc[0]
        df.round({"t": 5, "dist": 3, "speed": 4, "brake": 4, "throttle": 4, "steer": 3, "lat_g": 5, "long_g": 5,
                  "yaw_rate": 4, "rpm": 1, "lat": 8, "lon": 8}).to_csv(tmp / f"{stem}.csv", index=False)
        context[stem] = {"from": "Garage 61", "picked": lap["picked"], "garage61_id": lap["id"], "garage61_lap": lap["lapNumber"],
                         "official_lap_time": lap["lapTime"], "TrackTempCrew_start": lap.get("trackTemp"),
                         "AirTemp_start": lap.get("airTemp"), "FuelLevel_start": lap.get("fuelLevel"), "fuel_used": lap.get("fuelUsed")}
    if len(context) < MIN_LAPS:
        shutil.rmtree(tmp)
        return 0, problems
    (tmp / "lap_context.json").write_text(json.dumps(context, indent=1), encoding="utf-8")
    (tmp / "sectors.json").write_text(json.dumps(sectors, indent=1), encoding="utf-8")
    tmp.replace(root / "laps" / name)
    return len(context), problems


def log_room(path: Path, g: Garage61) -> None:
    """What Garage 61 says is left after each lap. Its limits aren't published, so this shows the pace it really allows."""
    new = not path.exists()
    with path.open("a", encoding="utf-8") as f:
        f.write(("time,left_overall,left_for_laps,asked_pause_s\n" if new else "")
                + f"{datetime.now():%Y-%m-%d %H:%M:%S},{g.room.get('Global', '')},{g.room.get('Bucket', '')},{g.pause_s:.0f}\n")


class Budget:
    """How many laps were fetched today, kept on disk so a restart doesn't start over."""

    def __init__(self, path: Path):
        self.path, self.today = path, date.today().isoformat()
        try:
            self.days = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            self.days = {}

    def left(self) -> int:
        return max(DAILY_LAPS - self.days.get(self.today, 0), 0)

    def spend(self, n: int = 1) -> None:
        self.days[self.today] = self.days.get(self.today, 0) + n
        write_whole(self.path, json.dumps(self.days).encode())


def lap_list(root: Path, g: Garage61, name: str, track: int) -> list[dict]:
    """Your laps on one track. Asked for once: your history before aaira doesn't change."""
    p = root / "raw" / "garage61_history" / f"lap_list_{slug(name)}.json"
    if not p.exists():
        write_whole(p, json.dumps(g.my_laps(track)).encode())
    return json.loads(p.read_text(encoding="utf-8"))


def run(root: Path, g: Garage61, ask=input, pause_s: float = PAUSE_S) -> None:
    home = root / "raw" / "garage61_history"
    thin = home / "days_with_too_few_good_laps.json"       # tried before: not worth trying again
    not_added = json.loads(thin.read_text(encoding="utf-8")) if thin.exists() else []
    budget = Budget(home / "laps_fetched_per_day.json")
    if not budget.left():
        print("Today's share is done. Run this again tomorrow.")
        return
    first_day = next(iter(our_days(root)), None)
    ids = {track_name(t): t["id"] for t in g.json("/tracks")["items"]}
    todo: list[tuple[str, list[dict], dict, object]] = []
    for name, track_id in TRACKS.items():
        if name not in ids:
            raise Garage61Error(f"Garage 61 doesn't list {name} anymore.")
        sectors, own = own_track(root, track_id)
        mine = load_lap(own)
        for session, laps in driving_days(lap_list(root, g, name, ids[name]), track_id, first_day).items():
            if session not in not_added and not (root / "laps" / session).exists():
                todo.append((session, sample(session, laps), sectors, mine))
    missing = sum(not original(root, x).exists() for _, laps, _, _ in todo for x in laps)
    if not todo:
        print("Everything is imported already.")
        return
    now = min(missing, budget.left())
    print(f"\n{len(todo)} driving days to import, {missing} laps still to download.")
    print(f"Now: {now} laps, about {now * (pause_s * 1.17 + 2) / 60:.0f} minutes. At most {DAILY_LAPS} a day, to go easy on Garage 61.")
    if ask("Press Enter to start (or type n to stop): ").strip().lower().startswith("n"):
        return
    for session, laps, sectors, mine in todo:
        print(f"\n{session}: {len(laps)} laps")
        for i, lap in enumerate(laps, 1):
            p = original(root, lap)
            if p.exists():
                continue
            if not budget.left():
                print(f"\nToday's {DAILY_LAPS} laps are done. Run this again tomorrow for the rest.")
                return
            budget.spend()                                 # before asking, so a failed request counts too
            try:
                data = g.get(f"/laps/{urllib.parse.quote(str(lap['id']), safe='')}/csv")
            except SlowDown:
                budget.spend(budget.left())
                raise
            except Garage61Error as e:
                if e.code not in (404, 410):
                    raise
                data = b""                                 # this lap's telemetry is gone: left out below, never asked for again
            write_whole(p, gzip.compress(data))
            print(f"  {i} of {len(laps)}", end="\r", flush=True)
            log_room(home / "allowance_log.csv", g)
            time.sleep(pause_s * random.uniform(1, 1.33))
        n, problems = build_session(root, session, laps, sectors, mine)
        for x in problems:
            print(f"  Left out {x}")
        print(f"  Added to your laps: {n} laps." if n else f"  Not added: fewer than {MIN_LAPS} good laps.")
        if not n:
            not_added.append(session)
            write_whole(thin, json.dumps(not_added, indent=1).encode())
    print("\nAll done." + (f" {len(not_added)} days had too few good laps." if not_added else ""))


def main() -> int:
    root = Path(__file__).resolve().parents[1]
    try:
        token = read_token()
        g = PoliteGarage61(token, API)
        g.json("/me")
        save_token(token)
        run(root, g)
        return 0
    except SlowDown:
        print("\nGarage 61 asked us to slow down, so that's it for today. Nothing is lost: run this again tomorrow.")
        return 0
    except KeyboardInterrupt:
        print("\nStopped. Run this again to go on where you left off.")
        return 0
    except Garage61Error as e:
        print(f"\n{e}")
        return 1


if __name__ == "__main__":
    sys.exit(main())
