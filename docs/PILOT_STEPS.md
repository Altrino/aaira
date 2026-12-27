# Labeling pilot: tonight's steps

Goal: label 30 corner runs with rubric v1.1, to see whether the labels are decidable before building more. Tonight's data is dev data only; the test set comes from a later, fresh session.

Rubric v1.2 adds `car_control` (lockup, snap or slide correction). v1.3 adds tie-breakers (line, rotation, car_control, throttle), a `previous_corner` cause (Y key) and "big mistake: label the first fault". v1.4 fixes the check order (brake point, pressure, release, lift, then line; first one outside your usual wins) and sorts the evidence table in that order. v1.5 separates pressure from release by the peak (about 4% or more higher = pressure; same peak, extra brake while easing off = release), puts `previous_corner` before an early lift when you arrive much slower than usual (2x), names line when it came first and forced the pedals, and wants a cause even on tiny losses.

Pass/fail (proposed, confirm before labeling):
1. At least 24 of 30 rows get a real cause (not insufficient_evidence).
2. Blind relabel of all 30 matches cause_1 on at least 80% (90% before any prompt tuning). Losses smaller than your normal spread are scored apart and do not count.
3. At most 6 of 30 rows need video.

## 0. One-time setup (5 min)

Double-click `setup.bat`. It makes a private Python environment (`.venv`) and installs each package. No activation needed; safe to run again. Works on Python 3.15.

`libibt` (a faster .ibt reader) is optional. If your Python has no ready-made version, setup skips it and the kit reads .ibt files with pyirsdk instead.

In all commands below, `python` means `.venv\Scripts\python` (run from this folder in PowerShell).

## 1. Drive with the data logger

Double-click `start_logger.bat` (or run `.venv\Scripts\python app\record_laps.py`). Three screens (pictures in `docs\screens`):
1. **Before you drive:** each session gets its own folder in `laps`, named track_car_date_time automatically (e.g. `laps\fuji-gp_corvette-z06-gt3-r_2026-12-14_1703`). Click **Start logging** (one-time iRacing settings are in the README). iRacing keeps its replays and .ibt files in its own folders. Leave smaller files off. Experiments on = staged mistakes for easy-win data. After 4 clean laps the window says **NEXT LAP: T3 BRAKE 20 m EARLY** one lap ahead (with where T3 is). On that lap it shows THIS LAP, counts down `T3 IN 200 m` and says it out loud about 6 s before. After the lap, the app checks the telemetry to see whether you did it (no click): only laps where it shows count as known answers. Braking scenarios only go to corners you brake for, lift only to flat ones. All 14 rubric causes take turns (`app\checklist.json`).
   **Focus Mode** (button in the checklist window, after 4 counted laps): pick a corner, save iRacing's reset point where the window counts down, then reset and repeat. A hit is within 0.03 s of the average of your best 3. 4 hits in 5 clears it, then it must hold in 2 of 3 full laps. Start those from the same reset point or from a new one at the start of the lap; reset before finishing a lap and that lap doesn't count. **Reset tally** starts the count again. Tries are kept as `<session>_tryNN.csv` next to the laps and never count as laps. Active reset only works when you are alone in the session. Numbers: `focus` in `app\checklist.json`.
2. **While driving:** the window stays on top. Follow its "Next" line. The first 3 laps are warm-up and don't count (or click Skip warm-up). After them, a smoke test checks that the files are saved.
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
python app\make_label_sheets.py laps\<session>
```
- Corners are shown by the track's official turn numbers (e.g. Daytona T1...T12, Lime Rock T1-T2 Big Bend...), from Lovely Track Data. Tracks it doesn't cover get T1, T2... in track order. Old sessions: add `--track-id "daytona 2011 road"` once. Prints the noise report: each corner's typical time, lap-to-lap spread and gate (2x spread, at least 0.02 s). A run counts as a real loss only if it's slower than your typical run there by more than the gate.
- Each run gets a `size` from its loss vs the reference: `easy_win` (over 0.3 s), `medium` (0.1 to 0.3 s), `fine_tune` (under 0.1 s). The 30-item sheet takes about a third of each, over-gate runs first.
- Obvious mistakes are kept out of that baseline and tagged `obvious_mistake = yes`: corners spoiled by an off with incident points (until the speed is back to usual; after contact, the rest of the lap), and runs slower than typical by more than 0.3 s or 5x the spread. They stay in the sheet to label.
- Warm-up laps and active-reset laps (the car jumps along the track, or an impossible lap time) are left out automatically. An off-track that cost incident points only takes out the corners it spoiled: the lap's other corners count, also as references. Offs with no incident points are legal track use: the lap stays clean.
- Writes into `pilot\<session>`: `<session>_label_30_corner_best.csv` (label this one, on the labeling screen), `<session>_all_runs_corner_best.csv` (everything), plots, corner positions and the noise report. Plain CSV: you never need to open them.
- `--reference stitched` compares each complex to your fastest run of it from any lap. `--reference external --ref-lap <lap csv>` compares to someone else's lap (keep that lap outside your laps folder).
- A lap read from a video needs `<lap>.source.json` next to it, with the video's measured error. Runs closer than twice that error stay off the 30-item sheet, and the labeling screen shows a rough 95% range (±, twice that error) beside the numbers and marks inputs inside it "too close". Pro sheets show as **Pro reference** on the home page. A lap from video also shows its line accuracy there: the share of the lap where the pro's line is placed within 0.5 m (hover for the rest). Their labels never count toward the AI Coach test set or label totals. Golden examples do count, tagged **vs pro**, and the exported example names the differences the video is too rough to show.
- Corners run brake to brake (30 m before one braking point to the next), and each corner is compared with its own fastest clean run (corner_best, the default). `--reference best_lap` compares with the fastest whole lap instead.

## 5. Label (about 1 min per item)

Double-click `label.bat`. Your browser opens the labeling screen (only your PC can see it). Pick a sheet, then for each item:
- **Look:** your traces (red) vs the reference (blue), including yaw rate (how fast the car turns, for rotation), the corner shaded, an orange line where the loss starts, and a GPS map of both lines. Hover for values. "Corner" and "Section" switch the zoom.
- **Read the table:** inputs that differ more than usual are yellow. Click a row to add it as evidence.
- **Pick:** the cause (keys 1-9, 0, Q-T), then a direction that fits it (Z X C B, or N for n/a; line is wider or tighter), optional second cause, Needed video (V). Invalid item (I) if it can't be labeled, with a reason.
- **Stuck?** Watch replay (P) jumps iRacing's replay there, and ticks Needed video.
- **Enter** saves and goes to the next unlabeled item. Arrow keys move without saving.

Rules:
- Cause = the first input that differs clearly, at or before where the loss starts.
- Fast corner, no braking, throttle eased? `lift`.
- Off track: label the input that caused it.
- Can't tell? `insufficient_evidence`. Don't guess.
- Write a note when an item makes you want to change the rubric.
- Found a really clear example? Press **O** (Golden example), tick the Driving Ethos ideas it shows, and say why in one line. The home page counts examples per idea (targets in `app\golden_targets.json`). Golden items become the prompt's examples, so they are never test items.
- Staged laps: what you were asked to do shows only after you save.

Labels save into the sheet as you go, plus a backup file next to it. Older .xlsx sheets still open here too.

## 6. Later (not tonight)

- In 3+ days, without looking at your labels: on the labeling screen's home page, click **Make blind relabel** (all 30, reshuffled), label it the same way, then click **Check agreement**. It prints PASS or FAIL for the three targets, and what to fix. That agreement is the ceiling.
- Give an expert the same 30 rows and run `label_agreement.py` on their file vs. yours.

## Files (all in `app`)

| File | What it does |
| --- | --- |
| lap_tools.py | Standard lap format, 1 m distance grid, and the per-corner input features |
| import_laps.py | .ibt or Garage 61 CSV to standard lap files |
| focus_mode.py | Focus Mode: practise one corner with active reset, timed against your best 3 |
| record_laps.py | Records laps live: start checks, checklist window, finish panel |
| logger_windows.py | The three screens and Windows voice |
| checklist.json | Data targets and checklist steps (edit freely) |
| suggest_corners.py | Plot and suggested corner boundaries |
| make_label_sheets.py | References, noise gate, features, grip used per corner, labeling sheets |
| golden_examples.py | Collects your golden examples into pilot\golden_examples.json for the prompt; golden_targets.json lists the ideas that need examples |
| excel_sheet.py | Label sheet columns and the rubric's label list (CSV; older Excel sheets still readable) |
| plot_run_vs_reference.py | Trace comparison picture per item (like Garage 61) |
| jump_to_replay.py | Jumps the iRacing replay to a corner run |
| label_app.py, label_app.html | The labeling screen (`label.bat`) |
| ai_coach.py, ai_coach_prompt.md, ai_coach_settings.json | The AI Coach: builds its prompt from the rubric and your goldens, writes the facts it reads per corner, and scores its answers against your labels |
| case_study.py | The Case study tab: your fastest corners or lap vs a pro's lap from video or a Garage 61 CSV export (kept in `raw\pro_laps`) |
| line_study.py | The My lines tab. For each corner: the time to gain (your best 3 runs vs your usual), up to 3 things to do, with the map and traces of each beside them. Steps that come before the time loss go first; "Pattern" = your other faster runs do it too, "Try it" = not shown yet. **Roundness** = smallest radius ÷ average radius through the turn (100% = one even arc, lower = squared off); **smallest radius** = how tight. **Best 3 / 5 / 10** = how many of your fastest runs are drawn, darker blue = faster; the steps always use your best 3. The tabs What to do, All runs, Ways and Inputs are views of the same corner. Reads laps and practice tries (`*_try*.csv`); saves nothing |
| driver_profile.py | The Profile tab: an introduction to you as a driver, from every track and car together. It reads from broad to detailed: who you are, everyday losses against mistakes, how often your top runs (3, 5, 10, 20 or all, you pick) match your optimum (your fastest run in that corner that session) on six parts of the Driving Ethos and what came with the misses, what you do well, what holds you back, what a coach would say about it with a real run of yours, how you're changing by week, month or session, the Ethos by track or car, then details to open. A change is called better or worse with "too early to be sure" or "within your normal variation" unless it is clear. Plain code on your laps, no AI. Each session is measured once and kept in `pilot\driver_profile.json`, so the history survives deleted laps. It opens on the last 30 days; a picker at the top shows any dates, with the laps per day, and compares two stretches. Method, confidence, limits and how to run it for another driver: [DRIVER_PROFILE.md](DRIVER_PROFILE.md) |
| example_review.py, example_tiers.json | The Examples tab: the corners proposed as examples for the AI Coach, and your Keep or Reject on each (saved in `pilot\example_picks.json`) |
| add_gps_from_ibt.py | Adds GPS from the .ibt to a session's laps (the finish panel runs it) |
| repair_old_session.py | Fixes sessions recorded before Dec 15 (lap times, missed off-tracks) |
| pilot_pass_fail.py | Pilot pass/fail against the three targets |
| make_blind_relabel.py | Blind relabel subset |
| label_agreement.py | Percent agreement, Wilson interval, Cohen's kappa, confusion table |

Checked on your first Daytona session and its .ibt. Older sessions: run `.venv\Scripts\python app\repair_old_session.py laps\<session>` then `.venv\Scripts\python app\add_gps_from_ibt.py laps\<session>`.
