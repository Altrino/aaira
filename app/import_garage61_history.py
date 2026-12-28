"""Step 2 of importing your old laps: bring them in from Garage 61, slowly, as normal sessions.

    import_garage61.bat       (or: .venv\\Scripts\\python app\\import_garage61_history.py)

Which laps (Albert, Dec 27): your own, on driving days with 8+ usable clean laps that our logger didn't record.
  Spa            every such day
  other TRACKS   breadth and recency: since SINCE, the newest DAYS_EACH days of every track and car. First the newest day
                 of each, then the one before, so stopping early still leaves a bit of everything.
Usable = Garage 61 calls it clean, it has telemetry, it isn't a race lap (traffic changes how you drive) and it isn't
one of the first 3 laps (warm-up, as in our logger).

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
import io
import json
import random
import re
import shutil
import sys
import time
import urllib.parse
from datetime import date, datetime, timedelta
from pathlib import Path

import pandas as pd

import track_turns
from case_study import driven_at, full_lap_time, garage61_lap, gps_gap_m, group_of, MPS_MAX
from check_garage61_history import API, Garage61, Garage61Error, from_garage61, read_token, save_token, track_name
from lap_tools import load_lap

# Garage 61's track name -> iRacing's own id, which also finds the turn numbers
SPA = "Circuit de Spa-Francorchamps Grand Prix Pits"
TRACKS = {
    SPA: "spa-2024-up",
    "Canadian Tire Motorsports Park": "mosport",
    "Circuit de Spa-Francorchamps Endurance": "spa-2024-combined",
    "Daytona International Speedway Road Course": "daytona-2011-road",
    "Fuji International Speedway Grand Prix": "fuji-gp",
    "Fuji International Speedway No Chicane": "fuji-nochicane",
    "Lime Rock Park Classic": "limerock-2019-classic",
    "Lime Rock Park Grand Prix": "limerock-2019-gp",
    "Mount Panorama Circuit": "bathurst",
    "Okayama International Circuit Full Course": "okayama-full",
    "Portland International Raceway Full Circuit": "portland-full",
    "Red Bull Ring Grand Prix": "spielberg-gp",
    "Road America Full Course": "roadamerica-2026-full",
    "Road Atlanta Full Course": "roadatlanta-full",
    "Sebring International Raceway International": "sebring-international",
    "Suzuka International Racing Course Grand Prix": "suzuka-grandprix",
    "Tsukuba Circuit 2000 Full": "tsukuba-2kfull",
    "Watkins Glen International Boot": "watkinsglen-2021-fullcourse",
    "Watkins Glen International Classic Boot": "watkinsglen-2021-fullnoloop",
    "WeatherTech Raceway at Laguna Seca 2026": "lagunaseca-2026",
}
SINCE = "2026-10-01"
DAYS_EACH = 2
# Garage 61's car name -> the name our logger uses, where they differ
CARS = {"Chevrolet Corvette Z06 GT3.R": "corvette-gt3-r"}

MIN_LAPS = 8               # usable laps a day needs: the profile wants 8 runs of a corner in one session
WARM_LAPS = 3
FASTEST = 3
SAMPLE = 15                # laps taken from one driving day
BREAK_H = 3                # a pause this long starts a new driving day
RACE = 3                   # Garage 61's sessionType
PAUSE_S = 15               # between two laps, plus up to a third more at random
LIST_PAUSE_S = 5           # between two lap lists
DAILY_LAPS = 400           # on Dec 27, 200 laps at this pace never touched the allowance (allowance_log.csv)
SAME_TRACK_M = 15          # typical GPS distance to another lap of yours; more means another layout
SAME_LENGTH = 0.01         # a published lap length further than this from the lap itself is not trusted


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


def driving_days(laps: list[dict], track_id: str, logged: set[tuple[str, str]]) -> dict[str, list[dict]]:
    """{session name: its laps in order}, newest first, for every car and driving day worth importing. logged: the
    (track and car, day) our logger recorded; '' as track and car = the whole day, from folders that don't name them."""
    out: dict[str, list[dict]] = {}
    by_car: dict[str, list[dict]] = {}
    for lap in sorted(laps, key=local_start):
        car, day = CARS.get(lap["car"]["name"], slug(lap["car"]["name"])), local_start(lap).date().isoformat()
        if usable(lap) and not {(f"{track_id}_{car}", day), ("", day)} & logged:
            by_car.setdefault(car, []).append(lap)
    for car, ls in by_car.items():
        days = [[ls[0]]]
        for a, b in zip(ls, ls[1:]):
            if local_start(b) - local_start(a) > timedelta(hours=BREAK_H):
                days.append([])
            days[-1].append(b)
        for d in days:
            if len(d) >= MIN_LAPS:
                out[f"{track_id}_{car}_{local_start(d[0]):%Y-%m-%d_%H%M}"] = d
    return dict(sorted(out.items(), key=lambda kv: driven_at(kv[0]), reverse=True))


def logged_days(root: Path) -> set[tuple[str, str]]:
    out = set()
    for p in (root / "laps").glob("*/"):
        if (d := driven_at(p.name)[:10]) and not from_garage61(p):
            out.add((group_of(p.name) if "_" in group_of(p.name) else "", d))
    return out


def spread_out(days: dict[str, list[dict]]) -> dict[str, list[dict]]:
    """The newest DAYS_EACH days of every track and car: first the newest of each, then the next."""
    rank: dict[str, int] = {}
    order = []
    for name in sorted(days, key=driven_at, reverse=True):
        g = group_of(name)
        rank[g] = rank.get(g, 0) + 1
        if rank[g] <= DAYS_EACH:
            order.append((rank[g], name))
    return {name: days[name] for _, name in sorted(order, key=lambda x: x[0])}         # stays newest first inside a round


def sample(session: str, laps: list[dict]) -> list[dict]:
    """The day's fastest laps plus random others, in driving order. The same pick every time, so a restart goes on."""
    fast = sorted(laps, key=lambda x: x["lapTime"])[:FASTEST]
    rest = [x for x in laps if x not in fast]
    picked = random.Random(session).sample(rest, min(SAMPLE - FASTEST, len(rest)))
    return [{**x, "picked": "fastest" if x in fast else "random"} for x in laps if x in fast or x in picked]


def known_track(root: Path, track_id: str) -> tuple[dict, Path] | None:
    """Lap length and sectors of a track you have a session on, and one of its laps to check the GPS against. Our logger's
    sessions first (they have iRacing's own numbers), then imported ones, so a track always keeps one length."""
    folders = [f for f in sorted((root / "laps").glob(f"{track_id}_*/"), reverse=True) if (f / "sectors.json").exists()]
    for folder in sorted(folders, key=from_garage61):
        files = sorted(folder.glob("*_lap*.csv"), key=lambda p: p.stat().st_size)
        sectors = json.loads((folder / "sectors.json").read_text(encoding="utf-8"))
        if files and sectors.get("track_length_m"):
            return sectors, files[len(files) // 2]
    return None


def new_track(track_id: str, text: str, lap_s: float) -> dict:
    """A track you have no session on: the lap length from the turn data, or else from the lap itself, which is a little
    long (0.1% at Spa: the distance driven, not iRacing's own)."""
    raw = pd.read_csv(io.StringIO(text))
    speed = raw["Speed"].astype(float)
    driven = float((speed if speed.max() <= MPS_MAX else speed / 3.6).mean() * lap_s)
    data = track_turns._read(track_turns.HERE / "cache" / f"{track_id}.json") or track_turns._download(track_id) or {}
    listed = float(data.get("length") or 0)
    ok = abs(listed / driven - 1) <= SAME_LENGTH
    return {"track_length_m": listed if ok else round(driven, 1), "track_id": track_id, "length_from": "turn data" if ok else "the lap itself"}


def original(root: Path, lap: dict) -> Path:
    return root / "raw" / "garage61_history" / "originals" / f"{slug(str(lap['id']))}.csv.gz"


def write_whole(path: Path, data: bytes) -> None:
    """All of the file or none of it, whenever you close the window."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".part")
    tmp.write_bytes(data)
    tmp.replace(path)


def build_session(root: Path, name: str, laps: list[dict]) -> tuple[int, list[str]]:
    """Turn one day's originals into a normal session folder. Returns (laps written, why others were left out)."""
    tmp = root / "raw" / "garage61_history" / "building" / name
    shutil.rmtree(tmp, ignore_errors=True)
    tmp.mkdir(parents=True)
    context, problems = {}, []
    track_id = name.split("_")[0]
    known = known_track(root, track_id)
    sectors, mine = (known[0], load_lap(known[1])) if known else (None, None)
    for lap in laps:
        text = gzip.decompress(original(root, lap).read_bytes()).decode("utf-8-sig")
        try:
            if not text:
                raise ValueError("Garage 61 doesn't have its telemetry anymore")
            if sectors is None:
                sectors = new_track(track_id, text, lap["lapTime"])
            length = float(sectors["track_length_m"])
            df = garage61_lap(text, length, lap["lapTime"])
            mine = df if mine is None else mine            # a new track: its first lap is the one to follow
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
    """Your laps on one track, since SINCE except for Spa. Asked for once."""
    recent = {} if name == SPA else {"after": f"{SINCE}T00:00:00Z"}
    p = root / "raw" / "garage61_history" / f"lap_list_{slug(name)}{f'_since_{SINCE}' if recent else ''}.json"
    if not p.exists():
        write_whole(p, json.dumps(g.my_laps(track, **recent)).encode())
        time.sleep(LIST_PAUSE_S)
    return json.loads(p.read_text(encoding="utf-8"))


def run(root: Path, g: Garage61, ask=input, pause_s: float = PAUSE_S) -> None:
    home = root / "raw" / "garage61_history"
    thin = home / "days_with_too_few_good_laps.json"       # tried before: not worth trying again
    not_added = json.loads(thin.read_text(encoding="utf-8")) if thin.exists() else []
    budget = Budget(home / "laps_fetched_per_day.json")
    if not budget.left():
        print("Today's share is done. Run this again tomorrow.")
        return
    ids = {track_name(t): t["id"] for t in g.json("/tracks")["items"]}
    logged, spa, others = logged_days(root), {}, {}
    print("Looking up which laps you have...")
    for name, track_id in TRACKS.items():
        if name not in ids:
            print(f"  Garage 61 doesn't list {name} anymore: skipped.")
            continue
        days = driving_days(lap_list(root, g, name, ids[name]), track_id, logged)
        (spa if name == SPA else others).update(days)
    wanted = {**spa, **spread_out(others)}
    todo = [(k, sample(k, laps)) for k, laps in wanted.items() if k not in not_added and not (root / "laps" / k).exists()]
    missing = sum(not original(root, x).exists() for _, laps in todo for x in laps)
    if not todo:
        print("Everything is imported already.")
        return
    now = min(missing, budget.left())
    groups = {group_of(k) for k, _ in todo}
    print(f"\n{len(todo)} driving days to import, {missing} laps still to download.")
    print(f"{len({x.split('_')[0] for x in groups})} tracks, {len({x.split('_')[1] for x in groups})} cars, {driven_at(min((k for k, _ in todo), key=driven_at))[:10]} to {driven_at(max((k for k, _ in todo), key=driven_at))[:10]}.")
    print(f"Now: {now} laps, about {now * (pause_s * 1.17 + 2) / 60:.0f} minutes. At most {DAILY_LAPS} a day, to go easy on Garage 61.")
    if ask("Press Enter to start (or type n to stop): ").strip().lower().startswith("n"):
        return
    for session, laps in todo:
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
        n, problems = build_session(root, session, laps)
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
