"""Shares which days you drove, so the Drive Streak widget on your iPhone can show them.

    share_activity.bat         (or: .venv\\Scripts\\python app\\share_activity.py): turn it on, and share now
    share_activity.bat --off   stop sharing (what's already on GitHub stays until you add --delete)
    share_activity.bat --off --delete   also remove the file from GitHub

Once it's on, the logger shares by itself each time you finish a session. It reads the names in laps\\ and counts the
lap files, nothing else. So a session it couldn't send (no internet) goes along with the next one.

What goes up, and it is public: the day, track, car and number of laps of each session. No lap times, no telemetry, no notes.
It is one file, activity.json, on a branch of its own ("activity"). Your code, your open edits and main are not touched.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BRANCH, FILE = "activity", "activity.json"
SENT = "refs/aaira/activity"                # what GitHub has, as of our last upload
SESSION = re.compile(r"^(?P<what>.+)_(?P<day>\d{4}-\d{2}-\d{2})(?:_\d{4})?$")
QUIET_S, FIRST_S = 30, 300                  # the logger never waits longer than QUIET_S; signing in can take minutes


class ShareError(Exception):
    """Something to tell the user in plain words."""


def git(*args: str, data: bytes | None = None, ask: bool = False) -> str:
    """ask: git may open the GitHub sign-in window. Otherwise it fails at once instead of waiting for someone."""
    env = {**os.environ} if ask else {**os.environ, "GIT_TERMINAL_PROMPT": "0", "GCM_INTERACTIVE": "never"}
    who = ["-c", "user.name=aaira", "-c", "user.email=aaira@users.noreply.github.com"]
    try:
        r = subprocess.run(["git", "-C", str(ROOT), *who, *args], input=data, capture_output=True, env=env,
                           timeout=FIRST_S if ask else QUIET_S, **({} if data is not None else {"stdin": subprocess.DEVNULL}))
    except FileNotFoundError:
        raise ShareError("Git is not installed.") from None
    except subprocess.TimeoutExpired:
        raise ShareError("GitHub took too long to answer.") from None
    if r.returncode:
        said = r.stderr.decode("utf-8", "replace").strip().splitlines() or ["git failed"]
        raise ShareError(next((x for x in said if x.startswith(("fatal:", "error:", "remote: error"))), said[-1]))
    return r.stdout.decode("utf-8", "replace").strip()


def is_on() -> bool:
    try:
        return git("config", "--local", "--default", "false", "--get", "aaira.shareactivity") == "true"
    except ShareError:
        return False


def sessions(laps: Path) -> list[dict]:
    """One row per day, track and car, oldest first. A session with only Focus Mode tries counts as driven, with 0 laps."""
    rows: dict[tuple[str, str, str], int] = {}
    for folder in laps.glob("*/"):
        m = SESSION.match(folder.name)
        if not m:
            continue
        n = sum(1 for _ in folder.glob("*_lap*.csv"))
        if not n and not any(folder.glob("*_try*.csv")):
            continue                        # the logger was open, but nothing was driven
        track, _, car = m["what"].partition("_")
        key = (m["day"], track, car)
        rows[key] = rows.get(key, 0) + n
    return [{"day": d, "track": t, "car": c, "laps": n} for (d, t, c), n in sorted(rows.items())]


def share(laps: Path, ask: bool = False) -> str:
    """Upload the list if it changed. Returns what to tell the user."""
    rows = sessions(laps)
    if not rows:
        return "No driving days to share yet."
    days = f"{len({r['day'] for r in rows})} driving days"
    text = '{"sessions": [\n' + ",\n".join(json.dumps(r) for r in rows) + "\n]}\n"
    blob = git("hash-object", "-w", "--stdin", data=text.encode())
    tree = git("mktree", data=f"100644 blob {blob}\t{FILE}\n".encode())
    try:
        if git("rev-parse", "-q", "--verify", f"{SENT}^{{tree}}") == tree:
            return f"{days}, already on GitHub."
    except ShareError:
        pass                                # never shared from this PC
    commit = git("commit-tree", tree, "-m", "Driving days")       # no history kept: always 1 commit
    git("push", "--force", "origin", f"{commit}:refs/heads/{BRANCH}", ask=ask)
    git("update-ref", SENT, commit)
    return f"{days} shared."


def after_session(laps: Path) -> None:
    """For the logger, once everything is saved. Never raises: sharing must not get in the way of recording."""
    try:
        if is_on():
            print("Sharing your driving days...")
            print(share(laps))
    except Exception as e:
        print(f"Driving days not shared ({e}). They go along next time. Your laps are saved.")


def main() -> int:
    ap = argparse.ArgumentParser(description="Share which days you drove with your iPhone widget.")
    ap.add_argument("--off", action="store_true", help="stop sharing")
    ap.add_argument("--delete", action="store_true", help="with --off: also remove the file from GitHub")
    args = ap.parse_args()
    try:
        if args.off:
            git("config", "--local", "aaira.shareactivity", "false")
            if args.delete:
                git("push", "origin", "--delete", BRANCH, ask=True)
                git("update-ref", "-d", SENT)
            print("Sharing is off." + (" The file is gone from GitHub." if args.delete else ""))
            return 0
        print("If a GitHub window opens, sign in. That's needed once.")
        print(share(ROOT / "laps", ask=True))
        git("config", "--local", "aaira.shareactivity", "true")     # only once it works
        print("Sharing is on: the logger does this by itself after each session.")
        return 0
    except ShareError as e:
        print(f"\nThat didn't work: {e}")
        return 1


if __name__ == "__main__":
    sys.exit(main())
