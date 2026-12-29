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
PER_COMBO = 3              # driving days of one track and car, newest first


def friend_laps(g, ids: dict, friend: str, home: Path) -> list[dict]:
    p = home / "lap_list.json"
    if not p.exists():
        laps: list[dict] = []
        while True:                        # one question for every layout we can place, not one each
            page = g.json("/laps", tracks=",".join(str(ids[n]) for n in H.TRACKS if n in ids), extraDrivers=friend,
                          group="none", limit=1000, offset=len(laps))
            laps += page["items"]
            if not page["items"] or len(laps) >= page["total"]:
                break
            time.sleep(H.LIST_PAUSE_S)
        H.write_whole(p, json.dumps([x for x in laps if (x.get("driver") or {}).get("slug") == friend]).encode())
    return json.loads(p.read_text(encoding="utf-8"))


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
        listed = home / "lap_list.json"
        ids = {} if listed.exists() else {track_name(t): t["id"] for t in g.json("/tracks")["items"]}
        laps = friend_laps(g, ids, a.friend, home)
        wanted = plan(laps)
        todo = [(s, ls) for s, ls in wanted if s not in thin and not (home / "laps" / s).exists()]
        left = sum(not H.original(home, x).exists() for _, ls in todo for x in ls)
        print(json.dumps({"laps_listed": len(laps), "usable": sum(map(H.usable, laps)), "days": len(wanted), "laps": sum(len(ls) for _, ls in wanted),
                          "still_to_download": left, "left_today": budget.left(), "sessions": {s: len(ls) for s, ls in wanted}}, indent=1))
        if a.plan:
            return 0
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
                    if e.code not in (404, 410):
                        raise
                    data = b""
                H.write_whole(p, gzip.compress(data))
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
