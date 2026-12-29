"""Laps for a teammate's own driver profile, kept apart from yours. Same rules as import_garage61.bat: from each driving day
with 8+ usable clean laps the 3 fastest plus random others, 15 at most; one lap at a time, sharing your daily cap.
From the aaira folder:
    .venv\\Scripts\\python app\\pull_friend_laps.py <friend> --plan     lists laps, downloads nothing
    .venv\\Scripts\\python app\\pull_friend_laps.py <friend>            goes on where it left off
Everything lands in raw\\garage61_friends\\<friend>\\ (its own laps\\ and pilot\\). Your laps\\ and pilot\\ are only read."""
import argparse, gzip, json, random, sys, time, urllib.parse
from collections import Counter
from pathlib import Path
ROOT = next(p for p in Path(__file__).resolve().parents if (p / "app" / "label_app.py").exists())      # also works from raw\\garage61_friends
sys.path.insert(0, str(ROOT / "app"))
import import_garage61_history as H
from case_study import driven_at, group_of
from check_garage61_history import API, TOKEN_FILE, Garage61Error, track_name

MAX_LAPS = 400             # in all
QUICK_LISTS = 7            # lap lists have their own small allowance: about 10, then one per 105 s
SLOW_LIST_S = 110
LIKELY = {"Circuit de Spa-Francorchamps Grand Prix Pits", "Lime Rock Park Grand Prix", "Sebring International Raceway International",
          "Fuji International Speedway Grand Prix", "Canadian Tire Motorsports Park", "Daytona International Speedway Road Course",
          "Circuit de Spa-Francorchamps Endurance"}      # asked first
MAX_FAILS = 3              # server errors in a row before giving up
ERROR_PAUSE_S = 60
PER_COMBO = 3              # driving days of one track and car, newest first


def friend_laps(g, ids: dict, friend: str, home: Path) -> list[dict]:
    """Their laps, one layout per question (Garage 61 answers 400 to many at once). Each answer is kept, so nothing is asked twice."""
    out, asked = [], 0
    for name in sorted(H.TRACKS, key=lambda n: n not in LIKELY):
        p = home / "lap_lists" / f"{H.slug(name)}.json"
        if not p.exists():
            if name not in ids:
                continue
            laps: list[dict] = []
            while True:
                time.sleep(0 if not asked else H.LIST_PAUSE_S if asked < QUICK_LISTS else SLOW_LIST_S)
                asked += 1
                page = g.json("/laps", tracks=ids[name], extraDrivers=friend, group="none", limit=1000, offset=len(laps))
                laps += page["items"]
                if not page["items"] or len(laps) >= page["total"]:
                    break
            laps = [x for x in laps if (x.get("driver") or {}).get("slug") == friend]
            H.write_whole(p, json.dumps(laps).encode())
            print(f"  {name}: {len(laps)} laps", flush=True)
        out += json.loads(p.read_text(encoding="utf-8"))
    return out


def plan(laps: list[dict]) -> list[tuple[str, list[dict]]]:
    """Newest day of every track and car first, then the next ones, up to MAX_LAPS."""
    days: dict[str, list[dict]] = {}
    for name, track_id in H.TRACKS.items():
        days.update(H.driving_days([x for x in laps if track_name(x["track"]) == name], track_id, set()))
    rank, order = Counter(), []
    for s in sorted(days, key=driven_at, reverse=True):
        rank[group_of(s)] += 1
        if rank[group_of(s)] <= PER_COMBO:
            order.append((rank[group_of(s)], s))
    out, n = [], 0
    for _, s in sorted(order, key=lambda x: x[0]):
        picked = H.sample(s, days[s])
        if n + len(picked) <= MAX_LAPS:
            out.append((s, picked))
            n += len(picked)
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("friend")
    ap.add_argument("--plan", action="store_true")
    a = ap.parse_args()
    home = ROOT / "raw" / "garage61_friends" / a.friend
    for x in ("laps", "pilot"):
        (home / x).mkdir(parents=True, exist_ok=True)
    own = H.known_track                    # lap length and layout from the friend's own sessions, else from yours
    H.known_track = lambda root, track_id: own(root, track_id) or own(ROOT, track_id)
    thin_file = home / "days_with_too_few_good_laps.json"
    thin = json.loads(thin_file.read_text(encoding="utf-8")) if thin_file.exists() else []
    budget = H.Budget(ROOT / "raw" / "garage61_history" / "laps_fetched_per_day.json")
    try:
        g = H.PoliteGarage61(TOKEN_FILE.read_text(encoding="utf-8").strip(), API)
        have = len(list((home / "lap_lists").glob("*.json")))
        ids = {} if have >= len(H.TRACKS) else {track_name(t): t["id"] for t in g.json("/tracks")["items"]}
        laps = friend_laps(g, ids, a.friend, home)
        wanted = plan(laps)
        todo = [(s, ls) for s, ls in wanted if s not in thin and not (home / "laps" / s).exists()]
        left = sum(not H.original(home, x).exists() for _, ls in todo for x in ls)
        print(json.dumps({"laps_listed": len(laps), "usable": sum(map(H.usable, laps)), "days": len(wanted), "laps": sum(len(ls) for _, ls in wanted),
                          "still_to_download": left, "left_today": budget.left(), "sessions": {s: len(ls) for s, ls in wanted}}, indent=1))
        if a.plan:
            return 0
        failed: list[Path] = []
        for s, ls in todo:
            for x in ls:
                p = H.original(home, x)
                if p.exists():
                    continue
                if not budget.left():
                    print("DAILY CAP reached. Run again tomorrow for the rest.")
                    return 0
                budget.spend()
                try:
                    data = g.get(f"/laps/{urllib.parse.quote(str(x['id']), safe='')}/csv")
                except H.SlowDown:
                    budget.spend(budget.left())
                    raise
                except Garage61Error as e:
                    if e.code not in (404, 410) and e.code < 500:
                        raise
                    data = b""                 # gone, or Garage 61 can't serve it: left out below
                    if e.code >= 500:
                        failed.append(p)
                        print(f"  lap {x['id']}: error {e.code}", flush=True)
                        time.sleep(ERROR_PAUSE_S)
                H.write_whole(p, gzip.compress(data))
                if data:
                    failed = []
                elif len(failed) >= MAX_FAILS:         # Garage 61 is down, not a few bad laps: ask for these again next time
                    for f in failed:
                        f.unlink(missing_ok=True)
                    print(f"STOPPED: {MAX_FAILS} laps in a row failed on Garage 61's side. Try again later.")
                    return 1
                time.sleep(H.PAUSE_S * random.uniform(1, 1.33))
            n, problems = H.build_session(home, s, ls)
            print(f"{s}: {n} laps" + "".join(f"\n  left out {x}" for x in problems), flush=True)
            if not n:
                thin.append(s)
                H.write_whole(thin_file, json.dumps(thin).encode())
        print("ALL DONE")
        return 0
    except H.SlowDown:
        print("Garage 61 asked us to slow down: done for today. Run again tomorrow.")
        return 0
    except Garage61Error as e:
        print(f"STOPPED: {e} (code {e.code})")
        return 1


if __name__ == "__main__":
    sys.exit(main())
