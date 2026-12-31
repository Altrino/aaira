# aaira: AI racing coach

Records your iRacing laps and builds labeling sheets. Your laps and sheets stay on your PC; only the app lives here, plus your driving days if you turn that on.

## First time (10 min)

1. Install **Git for Windows** from [git-scm.com](https://git-scm.com/download/win). Default options are fine.
2. Open PowerShell and run:
   ```
   cd "C:\Users\Albert Huang"
   git clone https://github.com/Altrino/aaira.git
   ```
   A browser window asks you to sign in to GitHub once. This makes the folder `C:\Users\Albert Huang\aaira`.
3. Double-click `setup.bat` in that folder. It also copies your laps and sheets from the old `AI Driving App` folder, if it finds one. It never overwrites or deletes anything.

## iRacing settings (once)

- Replay recording on (Options > Replay).
- Borderless or windowed mode, so the checklist window stays visible.
- For data sessions: Test Drive, fixed weather and time of day, same car across tracks.
- The first 3 laps are warm-up and don't count. Already warm? Click Skip warm-up and every lap counts, from the one you're driving.

## Every day

- **Drive:** double-click `start_logger.bat`.
- **Label:** double-click `label.bat`. Your browser opens the labeling screen.
- **Get the latest version:** double-click `update.bat`. It shows what changed and re-runs setup only when needed.

**Once, for your old laps:** `check_garage61.bat` lists what Garage 61 has from before aaira and tests two laps. Then `import_garage61.bat` brings them in, a few at a time (every good Spa day, then your two newest good days of each other track and car since October): run it once a day until it says all done. Both need a [Garage 61 API token](https://garage61.net/developer/applications), kept on your PC outside this folder.

**Once, for the iPhone widget (optional):** `share_activity.bat` puts your driving days on GitHub, where the widget reads them, and from then on the logger does it after each session. It's public: the day, track, car and number of laps of each session, nothing else. `share_activity.bat --off --delete` stops it and removes the file.

Then follow [docs/PILOT_STEPS.md](docs/PILOT_STEPS.md) for driving, sheets and labeling.

## What's where

| Folder | What's in it |
| --- | --- |
| *(top)* | The buttons: `setup.bat`, `start_logger.bat`, `label.bat`, `update.bat` |
| `app` | The program, its settings (`checklist.json`) and track files |
| `docs` | Steps, screenshots, example sheet |
| `laps` | Your recorded sessions, one folder each, named track_car_date_time (on your PC only) |
| `pilot` | Your labeling sheets (on your PC only) |
| `raw` | .ibt files, exports, backup zips (on your PC only) |

## Appendix

- **What never gets uploaded:** what's in `laps`, `pilot`, `raw`, `sheets`, `.ibt` and replay files, label sheets, and `.venv` (see `.gitignore`). The one exception is the list of driving days above, only if you turn it on.
- **Your own edits** (for example to `app\checklist.json`) are kept when you update. If an update can't merge them, it stops and changes nothing.
- **Undo a bad update:** in PowerShell in the folder, `git log --oneline` lists versions; `git checkout <id>` goes back to one, `git checkout main` returns to the latest.
- **Commands:** PowerShell blocks venv activation, so always run Python as `.venv\Scripts\python`, e.g. `.venv\Scripts\python app\make_label_sheets.py laps\<session>`.
- **Corner names** come from [Lovely Track Data](https://github.com/Lovely-Sim-Racing/lovely-track-data) (CC BY-NC-SA 4.0, Lovely Sim Racing), downloaded once per track. A track it doesn't cover yet (e.g. Fuji) gets corners T1, T2... in track order; to name them, add `app\tracks\turns\<track>.json` in the same format.
