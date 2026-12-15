# aaira: AI racing coach

Records your iRacing laps and builds labeling sheets. Your laps and sheets stay on your PC; only the app lives here.

## First time (10 min)

1. Install **Git for Windows** from [git-scm.com](https://git-scm.com/download/win). Default options are fine.
2. Open PowerShell and run:
   ```
   cd "C:\Users\Albert Huang"
   git clone https://github.com/Altrino/aaira.git
   ```
   A browser window asks you to sign in to GitHub once. This makes the folder `C:\Users\Albert Huang\aaira`.
3. Double-click `setup.bat` in that folder. It also copies your laps and sheets from the old `AI Driving App` folder, if it finds one. It never overwrites or deletes anything.

## Every day

- **Drive:** double-click `start_logger.bat`.
- **Get the latest version:** double-click `update.bat`. It shows what changed and re-runs setup only when needed.

Then follow [PILOT_STEPS.md](PILOT_STEPS.md) for driving, sheets and labeling.

## Appendix

- **What never gets uploaded:** `laps`, `pilot`, `sheets`, `.ibt` and replay files, Excel sheets, and `.venv` (see `.gitignore`).
- **Your own edits** (for example to `checklist.json`) are kept when you update. If an update can't merge them, it stops and changes nothing.
- **Undo a bad update:** in PowerShell in the folder, `git log --oneline` lists versions; `git checkout <id>` goes back to one, `git checkout main` returns to the latest.
- **Commands:** PowerShell blocks venv activation, so always run Python as `.venv\Scripts\python`, e.g. `.venv\Scripts\python prep_pilot.py laps\spa_1`.
