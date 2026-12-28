# The driver profile

An introduction to a driver, made from their laps by plain code. No AI and no labels go into any grade. The same laps always give the same numbers. Code: `app/driver_profile.py` (numbers), `app/label_app.html` (page).

## Make one for another driver

1. Make a new, empty folder for them. One folder = one driver. Never mix two drivers' laps.
2. Put each session in `laps\<track>_<car>_<YYYY-MM-DD_HHMM>\`. Laps from the logger work as they are. `app\import_laps.py` turns an iRacing `.ibt` file or a CSV export into laps. A folder with another name is skipped, and the page says so.
3. Run `.venv\Scripts\python app\label_app.py --root <their folder>` and open **Profile**.

No label sheet is needed: corners are found from the laps. A session needs 8 clean runs through a corner before that corner counts.

**What it takes to trust it:** 30 or more corners over 3 or more tracks, and more than one car. With less, the page still works, shows "?" where it can't grade, and says what limits it.

**Tested so far:** on one driver's laps only, including a copy with no labels and no history. The method is the same for anyone, but no second driver has been through it yet. Garage 61 exports load; exports from other tools haven't been tried.

## The order of the page

Titles name the section or state its fact, never a question or a repeat of the headline, each leading to the next: "Your Power Level" (the chart), what came with the weakest one (always the same three steps: what happens, what came with it, what Coach says), how much of the lost time is everyday driving, "Six Pointed Ethos, Broken Down", "When Your Min Speed Drops" (a preview, open for the bars), "Your Strengths", whether a track or car stands out. Weak points that share a cause join the same story, so nothing is told twice. Advice lives only with Coach. Definitions, side numbers and the example run are folded away.

A strength has to be consistent and worth time. Two are about the whole corner: no big loss in at least 95% of corners, and a usual corner within 1% of your best. The others are mistakes you make in at most 5% of your runs, no more often than normal, that clearly cost at least 0.02 s when you do. The dearest come first, and the page shows three. "Refresh insight" brings up the next three: points graded A whose misses cost time (tagged Time), then rare mistakes with no clear cost and your most repeatable car (tagged Consistency). The headline only uses the first kind.

**The story is chosen by fixed rules, not by AI:** the weakest point is the one with the worst grade gap. What came with it is, for a result (entry or exit speed), the thing you did that was most over-represented on those runs, and only if the link is clear. For the things you do, it's the most common part of the miss. Coach's words are fixed text per cause. The same laps always give the same story.

## How a grade is made

1. **Your optimum** is your fastest counted run in a corner, that session.
2. **Match:** how often your other runs (all, or your top 3, 5, 10 or 20) are as good as the optimum on that measure. A run is off ("too much") when it differs by more than twice your usual spread there. This one rule counts in every row, in the rest of the profile, on the labeling page and in the driving app, and is set in `app/variance_settings.json`.
3. **Your normal:** how often any two of your runs match each other.
4. **Times as often** = how often you miss, divided by how often any two of your runs miss each other. A = up to 1.25 times, B = up to 1.75, C = up to 2.25, D = up to 2.75, then E. The step is our choice.

| Part of the Ethos | Measured by | Trust |
|---|---|---|
| **What you do** | | |
| Maximize braking | brake point (too early or too late) and peak pressure, both ways. Never min speed | measured |
| Balance the path | missed = a clearly tighter arc than your fastest run, or clearly further from the inside (GPS), at the slowest point. Or wide on exit: clearly further from the inside 50 m later, or having to lift again without sliding, which often keeps the car from running wide. Turn-in starts the line, and the driver shapes it to the exit | measured |
| Use the grip | missed = less g than your fastest run **and** you asked for less (front tires worked less, or less pedal), while trail braking or on the way out. Or the throttle came clearly later, without the car pushing or sliding. That is named by its cause: "held the brake longer" when the later brake release explains at least half of the delay (or you braked where the fastest run didn't), otherwise a wait of its own | measured, slip is an estimate |
| Stay within the grip | way in: too much brake, over-rotated, or clearly more ABS. Way out: slid on the throttle or too much throttle | rough guess |
| **What you get** | | |
| Entry speed | speed at your fastest run's turn-in point | measured |
| Exit speed | speed at the exit | measured |

**Entry speed and exit speed** trade against each other: the line decides which you get more of. In our laps (1,410 runs) the trade is real but small.

**How grip is measured.** Using the grip means being on the verge of understeer or oversteer, also on a slower line, so g alone can't tell.
1. *Grip made:* braking or accelerating plus cornering g, as a share of the most you've shown in that corner at that speed and in that direction. Read at the same places for every run: turn-in to the slowest point, and from there to full throttle.
2. *Grip asked:* the pedal, and front slip = steering beyond what the car's path needs. What the path needs comes from the session's own gentle cornering (0.25 to 0.7 g).
3. The verdict, against your fastest run. A slide and clearly more ABS always count as past the grip. Having to lift again does not: it mostly means the throttle came too early for the line, so it counts under Balance the path. "Use the grip" and "Stay within the grip" are two ends of one scale, so both split into way in and way out. Laps without ABS data skip that check. iRacing doesn't record when TC steps in:

| Car made | You asked for | Counts as |
|---|---|---|
| Less g | Less steering or pedal | Unused grip |
| Less g | More steering | Neither: a small push costs no clear time (0.008 s ±0.010, 128 runs) |
| Less g | More steering, less brake (trail braking) | Braked too early, when the brake point was earlier too: you come off the brake sooner to keep the speed, then need more steering |
| Less g | More pedal only | Past the grip: too much pedal |
| Less g | Same | Neither, the laps don't say why |
| Same or more g | Anything | Fine |

Before Dec 28, less g alone counted as unused, which blamed runs that were already at the edge (over half of them).

**Min speed has no grade.** It is an outcome of line, braking and grip, and "carry more speed" is no advice to a driver who is already fast. "When your min speed drops" has one bar per thing that was off instead: how often min speed was low on those runs. Compare each with the last bar, runs where nothing was off. Advice on the page always names something you do.

**How the arc is measured.** Radius = speed divided by how fast the car turns (yaw rate), averaged over about 12 m either side of the slowest point. Place = meters from the fastest run's line at its slowest point. Without GPS, only the arc counts.

**Causes** in the colors are what came with a miss, not proof. "Tight on exit" is still closer to the inside than the fastest run 50 m after the slowest point. Tight on entry was as common on good runs, so it isn't shown. "No cause found" is partly normal variation.

## Which laps are compared

Only laps with the **same track, the same car and the same iRacing season**. A season update can change the car, the tires or the track, so a faster lap from another season proves nothing.

- One rule for the whole app, `comparable_group` in `app/driver_profile.py`. Lap times in the profile, My lines and Case study all use it.
- Grades compare runs inside one session, so they are safe across seasons, and so is following them over time.
- A season starts the day its update comes out, not when its races start. Add each new date to `SEASON_STARTS`. Without it, the app assumes the second Tuesday of March, June, September or December.
- An outside lap (a pro, Garage 61) has no driving date, so it counts for the season you added it in.
- Patches inside a season are not told apart.

**Old laps from Garage 61** (`import_garage61.bat`): from each driving day with 8 or more usable clean laps, the 3 fastest and random others, 15 at most. The fastest are a little over-represented, so on long days "all runs" can look slightly better than your real average. Race laps, the first 3 laps of a session and laps Garage 61 doesn't call clean are not taken. Away from Spa it takes the two newest such days of each track and car since October 2026, so the profile covers how you drive now on many tracks. On a track our logger hasn't recorded, the lap length comes from the turn data or the lap itself (within about 0.2%) and turns may be our own count.

## What is left out, and why

| Left out | Rule |
|---|---|
| Incidents | from where it happened until the speed is back to normal. After contact, the rest of the lap |
| A bad (or lucky) corner before | arriving 2 normal spreads, and at least 3 km/h, off your usual speed. Not if you were already braking: that is this corner's own early braking |
| Big losses | over 0.3 s off your usual: spins, saves, traffic. They are still counted under "Everyday driving or mistakes?" |
| Never counted at all | warm-up laps, staged mistakes, reset practice, impossible lap times, missing samples |

An off with no incident points counts as normal driving. The laps don't show traffic that costs less than 0.3 s, tire wear, fuel load or weather, so those stay in.

The exclusions change the grades only, not the other sections of the page.

## How sure a grade is

- **Percent sure** = the chance the grade stays the same with many more laps like these. **Likely B to C** = where it lands 8 times in 10.
- The sample is the corner, not the run: all runs in a corner share one optimum. Counting runs made the error 2 to 3 times too small. With 4 or more sessions, the error is also taken between sessions, and the larger one is used.
- **"?"** = fewer than 15 corners, or an error over one grade.
- **Checked** by redrawing corners from real laps 3,500 times per size: with 44 corners, grades claimed 75% sure on average were right 76% of the time. With 25: 75% claimed, 73% right. With 15: 78% claimed, 73% right. Under 15 isn't graded.
- It doesn't cover what the laps can't show, or whether the measure is the right one for the idea.

## Headline, "What holds you back" and coach tips

They follow the six points: every point below A, worst first. For the four things you do, the page names the most common part of the miss. Entry and exit speed are results, so there it names what showed up clearly more often than on your matching runs. "Seconds each" = slower than your matching runs in the same corner. The example is the real run that lost the most that way, never one from a label sheet. The tips are fixed text.

## Snapshots: how you change

- The page opens on the last 30 days. The picker at the top switches to all laps, a month, or any dates. Its calendar shows the laps counted each day (no warm-up or reset practice).
- **Compare with** draws another snapshot as a dashed line on the chart and says in each row whether the grade really changed.
- A snapshot isn't a saved picture. It is made again from the history in `pilot\driver_profile.json`, so old and new pages follow today's rules and compare fairly. If a rule changes, old snapshots change with it.
- To see growth, compare stretches that don't overlap, such as two months.
- **Changed** = beyond 2.6 standard errors of the difference, because six rows are checked at once. When two snapshots share laps, only the new laps' share counts. A different letter alone can be chance.
- Each snapshot is graded against your best at that time. If your best gets faster, the grade can stay the same or drop.
- The history survives deleted laps. A history file the app can't read or that comes from older rules is set aside as a backup, never overwritten. It exists only on your PC, so copy it now and then.

## What a grade does not say

- An A is not the car's limit. You are only compared with yourself, so a habit on every lap, even your fastest, doesn't show. Only a faster driver's laps can show that.
- Two drivers' grades can't be ranked against each other.
- The colors in a bar are what came with a miss, not proof of the cause.
- **Tight on exit** = 50 m after the slowest point, the car was clearly closer to the inside than on the fastest run (GPS). It replaced "more brake" in the path row, which only repeated the min speed row. "Tight on entry" was tested and left out: being inside before the corner was about as common on runs with a normal arc.
- **No cause found** includes corners without a usable GPS line and plain lap-to-lap variation.
- The parts overlap: a low min speed also hurts the exit.

## How we got here (Dec 26 and 27, 2026)

| First version | Problem | Now |
|---|---|---|
| Low min speed = overslowing | Two different things: a tighter arc also lowers it | Split by cause |
| Corner tables | The rest of the app does that | The whole driver first, details further down |
| Slowest runs against faster runs | Hard to read, and only explains bad runs | Everything against your optimum |
| Optimum = average of the best 3 | The question is how often the top runs match the very best | Fastest run, and you pick how many runs to measure |
| Braking judged with min speed | A missed brake point can still reach a good min speed | Braking scored on point and pressure only |
| Tight arc = use more track | The track is usually used already | Squaring the corner more than needed, checked against exit speed |
| Headline and tips against your usual run, grades against your fastest | They could disagree: "you overbrake" next to an A for braking | One source: headline, "What holds you back" and coach tips come from the six points |
| Any extra pedal = overbraking | Braking late forces it, so the brake point is the mistake | Overbraking only counts when you didn't brake late |
| Top 20 on any data | Few corners have 20 clean runs, so it showed only the longest sessions | Grayed out below half of your corners |
| "Better than luck" | Read as a bar for being optimal | "Your normal" |
| Green row = "fine" | No gap to yourself isn't proof you're at the limit | "No clear gap to your fastest run" |
| Error counted per run | Far too sure: a grade could rest on chance | Error per corner and session, percent sure on every grade |
| Every run counted | A bad corner before says nothing about this one | The exclusions above |

Changing the rules: raise `MEASURED` when a per-run number changes. Raise `VERSION` only if old numbers become wrong, because sessions whose laps were deleted are then lost.
