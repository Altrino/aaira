# Labeling pilot: tonight's steps

Goal: label 30 corner runs with rubric v1.1, to see whether the labels are decidable before building more. Tonight's data is dev data only; the test set comes from a later, fresh session.

Rubric v1.2 adds `car_control` (lockup, snap or slide correction).

Pass/fail (proposed, confirm before labeling):
1. At least 24 of 30 rows get a real cause (not insufficient_evidence).
2. Blind relabel of all 30 matches cause_1 on at least 24.
3. At most 6 of 30 rows need video.

## 0. One-time setup (5 min)

Double-click `setup.bat`. It makes a private Python environment (`.venv`) and installs each package. No activation needed; safe to run again. Works on Python 3.15.

`libibt` (a faster .ibt reader) is optional. If your Python has no ready-made version, setup skips it and the kit reads .ibt files with pyirsdk instead.

In all commands below, `python` means `.venv\Scripts\python` (run from this folder in PowerShell).

## 1. Drive with the data logger

Double-click `start_logger.bat` (or run `.venv\Scripts\python app\record_laps.py`). Three screens (pictures in `docs\screens`):
1. **Before you drive:** each session gets its own folder in `laps`, named track_car_date_time automatically (e.g. `laps\fuji-gp_corvette-z06-gt3-r_2026-12-14_1703`). Click Start (one-time iRacing settings are in the README). iRacing keeps its replays and .ibt files in its own folders. Leave smaller files off. Experiments on = staged mistakes for easy-win data. After 4 clean laps the window says **NEXT LAP: T3 BRAKE 20 m EARLY** one lap ahead (with where T3 is). On that lap it shows THIS LAP, counts down `T3 IN 200 m` and says it out loud about 6 s before. After the lap, the app checks the telemetry to see whether you did it (no click): only laps where it shows count as known answers. Braking scenarios only go to corners you brake for, lift only to flat ones. All 14 rubric causes take turns (`app\checklist.json`).
2. **While driving:** the window stays on top. Follow its "Next" line. The first 3 laps are warm-up and don't count. After them, a smoke test checks that the files are saved.
3. **Finish session:** shows your 3 biggest time losses, finds the .ibt and adds its GPS to your laps, waits for the replay (Replay > Save in iRacing; it ticks itself), and asks for a short note per section.

The logger turns iRacing's disk telemetry on by itself, so no Alt+L.

Then the same at Daytona, same car. It gets its own folder automatically.

Details: targets and steps live in `app\checklist.json` (edit freely). To make an .exe: `.venv\Scripts\python -m pip install pyinstaller`, then `.venv\Scripts\pyinstaller --onefile app\record_laps.py`, and put `checklist.json` next to it.

## 2. No logger? Convert files after driving

Skip this step if you used the logger.

From the iRacing .ibt file (in Documents\iRacing\telemetry):
```
python app\import_laps.py ibt "path\to\session.ibt" laps\my_import
```
From Garage 61 CSV exports instead: fill in `app\garage61_columns_TEMPLATE.json` with the export's column names (save as `garage61_columns.json`), put one CSV per lap in a folder, then:
```
python app\import_laps.py csv exports\session1 laps\my_import --map garage61_columns.json
```
Out-laps, in-laps and pit laps are dropped automatically.
Kept per sample: time, distance, speed, brake, throttle, steering, gear, RPM, g-forces, rotation, GPS.
Kept once per lap (`lap_context.json`): fuel, tire wear and temps, track and air temp.
If the file has no GPS, line columns stay blank.

## 3. Track file (optional, skip tonight)

Not needed: sections come from iRacing's own sectors, and corners are found automatically from your fastest lap. Later, for finer complexes, `python app\suggest_corners.py laps\<session>` suggests corners to hand-edit into `app\tracks\<track>.json`.

## 4. Build the sheets

```
python app\make_label_sheets.py laps\<session> --reference best_lap
```
- Corners are shown by the track's official turn numbers (e.g. Daytona T1...T12, Lime Rock T1-T2 Big Bend...), from Lovely Track Data. Tracks it doesn't cover get T1, T2... in track order. Old sessions: add `--track-id "daytona 2011 road"` once. Prints the noise report: each corner's typical time, lap-to-lap spread and gate (2x spread, at least 0.02 s). A run counts as a real loss only if it's slower than your typical run there by more than the gate.
- Each run gets a `size` from its loss vs the reference: `easy_win` (over 0.3 s), `medium` (0.1 to 0.3 s), `fine_tune` (under 0.1 s). The 30-item sheet takes about a third of each, over-gate runs first.
- Obvious mistakes are kept out of that baseline and tagged `obvious_mistake = yes`: laps with incident points, and runs slower than typical by more than 0.3 s or 5x the spread. They stay in the sheet to label.
- Warm-up laps and active-reset laps (the car jumps along the track, or an impossible lap time) are left out automatically. Laps with an off-track that cost incident points stay as items but are never used as a reference or for noise. Offs with no incident points are legal track use: the lap stays clean.
- Writes into `pilot\<session>`: `<session>_label_30_best_lap.xlsx` (label this one), `<session>_all_runs_best_lap.xlsx` (everything), plots and the noise report.
- `--reference stitched` compares each complex to your fastest run of it from any lap. `--reference external --ref-lap <lap csv>` compares to someone else's lap (keep that lap outside your laps folder).
- Start with best_lap tonight. Same rubric for all three later.

## 5. Label (about 1 min per item, 30-45 min)

Open `<session>_label_30_best_lap.xlsx`. For each row fill the yellow columns:
- `cause_1` (dropdown): the first input that differs from the reference before the time loss grows. Follow the decision procedure in the project doc.
- `direction` (dropdown): early, late, more, less.
- `cause_2` (optional): a second contributing cause.
- `confidence`: sure or unsure.
- `needed_video` (dropdown): yes if you couldn't decide from the plot alone.
- `evidence`: the column(s) you based it on, e.g. `d_brake_on_m -11`.

Rules:
- Start with the `plot` link: your traces vs the reference, corner shaded.
- Stuck? Watch the replay: with iRacing open on that replay, run `python app\jump_to_replay.py` plus the `replay` cell (e.g. `python app\jump_to_replay.py 0 343.9`). Then set `needed_video` to yes, since the model can't see video.
- An input "differs clearly" only if its `d_` value is bigger than the `spread` tab shows for that corner.
- `gap_grows_at_m`: where the time loss starts building (meters from the corner start). Look for the cause at or before it.
- Fast corner, no braking, throttle eased? Use `lift`.
- `offtrack_here`: iRacing reported the car off track in this corner (and on what: grass, gravel...). The off-track is the result; label the input that caused it.
- `d_*` columns are run minus reference. Positions (`_m`) are meters from the corner's start, so `d_brake_on_m = -11` means you braked 11 m earlier.
- `d_line_*` columns: meters off the reference line (+ = more to the inside). `ctx_*` columns: fuel and temps for that lap.
- If you can't tell, use `insufficient_evidence`. Don't guess.
- Write a note when a row makes you want to change the rubric. Those notes are the point of the pilot.

## 6. Later (not tonight)

- In 3+ days, without looking at your labels: `python app\make_blind_relabel.py pilot\<session>\<session>_label_30_best_lap.xlsx` (all 30, reshuffled, saved next to it as `..._blind_relabel.xlsx`), label it, then `python app\label_agreement.py <label sheet> <blind relabel sheet>`. That agreement is the ceiling.
- Then `python app\pilot_pass_fail.py <label sheet> <blind relabel sheet>` prints PASS or FAIL for the three targets, and what to fix.
- Give an expert the same 30 rows and run `label_agreement.py` on their file vs. yours.

## Files (all in `app`)

| File | What it does |
| --- | --- |
| lap_tools.py | Standard lap format, 1 m distance grid, and the per-corner input features |
| import_laps.py | .ibt or Garage 61 CSV to standard lap files |
| record_laps.py | Records laps live: start checks, checklist window, finish panel |
| logger_windows.py | The three screens and Windows voice |
| checklist.json | Data targets and checklist steps (edit freely) |
| suggest_corners.py | Plot and suggested corner boundaries |
| make_label_sheets.py | References, noise gate, features, labeling sheets |
| excel_sheet.py | Excel sheet with dropdowns, rubric tab |
| plot_run_vs_reference.py | Trace comparison picture per item (like Garage 61) |
| jump_to_replay.py | Jumps the iRacing replay to a corner run |
| add_gps_from_ibt.py | Adds GPS from the .ibt to a session's laps (the finish panel runs it) |
| repair_old_session.py | Fixes sessions recorded before Dec 15 (lap times, missed off-tracks) |
| pilot_pass_fail.py | Pilot pass/fail against the three targets |
| make_blind_relabel.py | Blind relabel subset |
| label_agreement.py | Percent agreement, Wilson interval, Cohen's kappa, confusion table |

Checked on your first Daytona session and its .ibt. Older sessions: run `.venv\Scripts\python app\repair_old_session.py laps\<session>` then `.venv\Scripts\python app\add_gps_from_ibt.py laps\<session>`.
