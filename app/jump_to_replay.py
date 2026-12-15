"""Jump the iRacing replay to one corner run.

Each row of the labeling sheet has a "replay" cell like "2 1834.6" (session number,
seconds into the session, already 3 s before the corner). With iRacing open and
that session's replay loaded:
    python app/jump_to_replay.py 2 1834.6

Replay times come from replay_index.json, which record_laps.py writes while you
drive. Laps from .ibt or Garage 61 files have no replay link yet.
"""

from __future__ import annotations

import sys


def main() -> None:
    if len(sys.argv) != 3:
        raise SystemExit("usage: python app/jump_to_replay.py <session_num> <seconds>")
    session_num, seconds = int(sys.argv[1]), float(sys.argv[2])

    import irsdk  # pip install pyirsdk

    ir = irsdk.IRSDK()
    if not ir.startup():
        raise SystemExit("iRacing is not running, or no replay is open.")
    ir.replay_search_session_time(session_num, int(seconds * 1000))
    ir.replay_set_play_speed(1)   # play at normal speed from there
    print(f"Jumped to session {session_num}, {seconds:.1f} s.")
    ir.shutdown()


if __name__ == "__main__":
    main()
