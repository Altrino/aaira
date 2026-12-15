"""Jump the iRacing replay to one corner run.

Each labeling item has a replay time like "2 1834.6" (session number, seconds into
the session, already 3 s before the corner). With iRacing open on that session's
replay:
    python app/jump_to_replay.py 2 1834.6
The labeling screen's Watch replay button does the same.

If iRacing isn't showing a replay yet, it opens the session's saved replay
(when its name is known) and waits for it to load. Then it asks iRacing to jump, then reads where the replay really is. If iRacing ignored
the jump, it steps there frame by frame instead (60 frames a second), and says
how far off it ended up.

Replay times come from replay_index.json, which record_laps.py writes while you
drive. Laps from .ibt or Garage 61 files have no replay link yet.
"""

from __future__ import annotations

import os
import sys
import time
from pathlib import Path

FPS = 60
CLOSE_S = 2.0
REPLAY_DIR = Path.home() / "Documents" / "iRacing" / "replay"
LOAD_WAIT_S = 90          # iRacing takes a while to load a replay


def open_replay(name: str) -> bool:
    """Open a saved .rpy in iRacing, like double-clicking it. False if not found."""
    p = REPLAY_DIR / name
    if not name or not p.exists() or not hasattr(os, "startfile"):
        return False
    os.startfile(str(p))   # Windows opens .rpy files with iRacing
    return True


def jump(session_num: int, seconds: float, replay_file: str = "", opened: str | None = None) -> str:
    """Returns one plain sentence for the person. replay_file: the session's saved .rpy
    name (from session_notes.json); opened: the .rpy this app opened last, if any."""
    import irsdk  # pip install pyirsdk

    ir = irsdk.IRSDK()
    if not ir.startup():
        if not open_replay(replay_file):
            where = f" ({replay_file})" if replay_file else ""
            return (f"Open this session's replay in iRacing first{where}: double-click it in "
                    f"Documents\\iRacing\\replay, wait until it plays, then press Watch replay again.")
        t0 = time.time()
        while not ir.startup():                         # wait for iRacing to load it
            if time.time() - t0 > LOAD_WAIT_S:
                return f"Opened {replay_file}, but iRacing hasn't loaded it yet. Press Watch replay again when it plays."
            time.sleep(2)
        time.sleep(3)
    elif replay_file and opened and opened != replay_file:
        return (f"This item is from another session. In iRacing, leave the current replay, "
                f"then press Watch replay again to open {replay_file}.")
    try:
        def where() -> tuple[int | None, float | None]:
            time.sleep(0.6)
            return ir["ReplaySessionNum"], ir["ReplaySessionTime"]

        num, now = where()
        if now is None:
            return "iRacing is open but no replay is playing. Load this session's replay, then try again."
        ir.replay_set_play_speed(0)                                   # pause, so the jump sticks
        ir.replay_search_session_time(session_num, int(seconds * 1000))
        num, now = where()
        if num != session_num or now is None or abs(now - seconds) > CLOSE_S:
            # Fallback: step there by frames from wherever the replay is now.
            if now is not None and num == session_num:
                ir.replay_set_play_position(irsdk.RpyPosMode.current, int(round((seconds - now) * FPS)))
                num, now = where()
        ir.replay_set_play_speed(1)
        if now is None or num != session_num:
            return (f"The replay didn't move to session {session_num}. Is the replay you have open "
                    f"the one saved at the end of this session?")
        off = now - seconds
        if abs(off) > CLOSE_S:
            return f"The replay moved, but landed {off:+.0f} s from the corner. Is this the right replay?"
        return "Replay is at the corner (3 s before it). Switch to iRacing."
    finally:
        ir.shutdown()


def main() -> None:
    if len(sys.argv) not in (3, 4):
        raise SystemExit("usage: python app/jump_to_replay.py <session_num> <seconds> [replay file name]")
    print(jump(int(sys.argv[1]), float(sys.argv[2]), sys.argv[3] if len(sys.argv) > 3 else ""))


if __name__ == "__main__":
    main()
