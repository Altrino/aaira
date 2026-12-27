"""The labeling sheet: a CSV (labeled in label_app.py), or the older Excel file with dropdowns."""

from __future__ import annotations

from pathlib import Path

import pandas as pd
from openpyxl import Workbook, load_workbook
from openpyxl.styles import Font, PatternFill
from openpyxl.utils import get_column_letter
from openpyxl.worksheet.datavalidation import DataValidation

from track_turns import fix_sheet_corners

RUBRIC_VERSION = "v1.5"

# label -> input signature (same wording as the rubric in the project doc)
LABELS = {
    "brake_point": "Brake onset meters earlier or later. Check the brakes in order: point, then pressure, then release; the first one outside your usual is cause 1, the next goes in cause 2",
    "brake_pressure": "Peak brake clearly different (about 4% or more), or reached over more meters, with the brake point inside your usual. Still pressure if a higher peak is also held longer",
    "brake_release": "Trail release ends earlier/later or tapers differently into the corner, with brake point and pressure inside your usual. Peak about the same and extra brake held only while easing off = release late",
    "rotation": "Same path, but the car turns differently for the steering: more steering for the same yaw (push), or a slide held over many meters. Pushed wide = rotation, not line",
    "line": "A different path on the map with normal steering for the yaw. If it came first and forced the pedals (tighter entry, so you braked early) = line, pedal in cause 2. If it only moved after the pedals = their result (write it in So). Pushed wide = rotation",
    "apex_position": "Apex (closest to the inside of the turn) earlier or later: judge it on the line map. The slowest point is not the apex",
    "coasting": "More meters with both pedals off between brake release and throttle",
    "throttle_pickup": "First throttle meters later while the car already points like your reference. Later because it wasn't pointed yet = rotation or line",
    "throttle_commit": "Slower ramp to full, partial throttle, or a lift after pickup",
    "lift": "Lift point or length differs (throttle eased earlier, later, more or longer). An entry input: check it right after the brakes. If your line forced the lift, the cause is line",
    "gear": "Different gear at minimum speed, or a shift at a different point",
    "car_control": "A sudden lockup, snap or catch (brake or steering spike, yaw that jumps) that no earlier input explains. If an input before it is outside your usual (e.g. less brake pressure into a slide), label that input and put car_control in cause 2. A slow, held slide = rotation",
    "complex_setup": "Corner gains or matches, but the complex exit loses more",
    "no_meaningful_loss": "Only when the loss is tiny and no input visibly differs. If you can see a reason, label it, however small the loss",
    "insufficient_evidence": "You lost time but no input shows why, or the loss came from the track (hit a bump or curb, ran into something): tick needed video, never label it line",
    # last, so the keys of the causes above stay the same (Y)
    "previous_corner": "Already slower at this corner's start, because the corner before went wrong. Entry speed down by 2x your usual or more = this is cause 1, and an early lift goes in cause 2",
}
# v1.4 (Dec 17, from the mixed 30 three-round review): fixed check order (brake point, pressure,
# release, lift, then line), "outside your usual" as the threshold, car_control only with no earlier
# input, bumps = insufficient_evidence + video, tiny losses = no_meaningful_loss.
# v1.5 (Dec 26, from the mixed 28 three-round review): pressure vs release decided by the peak,
# a much slower arrival beats an early lift, a line that forced the pedals beats those pedals (Albert:
# on the limit, the planned line shapes the need for pedal inputs), and tiny losses get a cause too
# (Albert: "there's always a reason for being slower"), which replaces v1.4's tiny-loss rule.
# Tie-breakers (v1.3, from Albert's repeat labels, Dec 15): where line, rotation, car_control and
# throttle overlap, the texts above say which wins. A big mistake with several things wrong:
# label the first fault (shown in the form's hint line).
DIRECTIONS = ["early", "late", "more", "less", "wider", "tighter", "higher", "lower", "n/a"]
# Which directions fit each cause (Albert's labels, Dec 14: line needs wider/tighter, and a
# direction that doesn't fit its cause, like "late" brake pressure, should not be possible).
DIRECTIONS_BY_CAUSE = {
    "brake_point": ["early", "late"], "brake_pressure": ["more", "less"], "brake_release": ["early", "late"],
    "rotation": ["more", "less"], "line": ["wider", "tighter"], "apex_position": ["early", "late"],
    "coasting": ["more", "less"], "throttle_pickup": ["early", "late"],
    "throttle_commit": ["early", "late", "more", "less"], "lift": ["early", "late", "more", "less"], "gear": ["higher", "lower"],
    "car_control": ["n/a"], "complex_setup": ["n/a"], "previous_corner": ["n/a"], "no_meaningful_loss": ["n/a"], "insufficient_evidence": ["n/a"],
}
# The sure/unsure column was dropped (Dec 14): all 60 first labels said "sure", so it carried no information.
# d_line_* columns: meters, + = closer to the inside than the reference.

# Columns Albert fills in, placed right after the identifying columns.
LABEL_COLS = ["cause_1", "direction", "cause_2", "needed_video", "evidence", "notes", "invalid_reason",
              "evidence_items", "golden", "golden_ideas", "golden_why",
              "labeled_on"]   # evidence_items: JSON of the evidence rows you picked (to compare with the LLM later)
# golden: "yes" = a high-quality example for the prompt; golden_ideas: the Driving Ethos ideas it shows
# (ids from golden_targets.json, comma-separated); golden_why: one line on why. Golden items go into the
# prompt as examples, so they must never be in the test set (golden_examples.py).
# labeled_on: "home" (label.bat) or "remote" (the private remote page), to check later that both give the same quality
# invalid_reason: the item can't be labeled (bad data, wrong corner split...). Such rows keep
# cause_1 empty, so agreement and pass/fail leave them out; the reasons show what to fix.
INVALID_REASONS = ["bad data", "wrong corner split", "reset or teleport", "not a real corner", "wrong reference", "other"]
ID_COLS = ["item_id", "lap", "complex", "corner", "reference",
           "complex_delta_s", "corner_vs_median_s", "size", "gate_s", "over_gate", "obvious_mistake", "experiment_cause", "experiment_corner", "corner_delta_s",
           "gap_grows_at_m", "offtrack_here", "plot", "replay"]
YES_NO = ["no", "yes"]   # needed_video: "yes" = the call could not be made from the traces alone


def write_sheet(items: pd.DataFrame, path: Path, spread: pd.DataFrame | None = None) -> None:
    """A .csv path writes a plain CSV (the default: labeling happens in label_app.py).
    A .xlsx path writes the older Excel sheet with dropdowns."""
    items = items.copy()
    for c in LABEL_COLS:
        if c not in items:
            items[c] = ""
    ids = [c for c in ID_COLS if c in items]
    rest = [c for c in items.columns if c not in ids + LABEL_COLS]
    items = items[ids + LABEL_COLS + rest]
    if Path(path).suffix == ".csv":
        items.to_csv(path, index=False)
        return

    wb = Workbook()
    ws = wb.active
    ws.title = "label"
    ws.append(list(items.columns))
    for row in items.itertuples(index=False):
        ws.append([None if (isinstance(v, float) and v != v) else v for v in row])

    # Header styling; label columns highlighted so they stand out.
    fill = PatternFill("solid", fgColor="FFF2CC")
    for j, name in enumerate(items.columns, start=1):
        cell = ws.cell(row=1, column=j)
        cell.font = Font(bold=True)
        if name in LABEL_COLS:
            cell.fill = fill
        if name == "plot":
            for i in range(2, len(items) + 2):     # clickable link to the comparison image
                c = ws.cell(row=i, column=j)
                if c.value:
                    c.hyperlink, c.style = str(c.value), "Hyperlink"
        ws.column_dimensions[get_column_letter(j)].width = max(10, min(24, len(name) + 2))
    ws.freeze_panes = ws.cell(row=2, column=ID_COLS.index("corner") + 2)

    # Lists live on a second sheet; dropdowns point at them.
    ref = wb.create_sheet("rubric")
    ref.append(["label", "input signature", "", "direction", "", "needed_video"])
    for i, (k, v) in enumerate(LABELS.items(), start=2):
        ref.cell(row=i, column=1, value=k)
        ref.cell(row=i, column=2, value=v)
    for i, d in enumerate(DIRECTIONS, start=2):
        ref.cell(row=i, column=4, value=d)
    for i, c in enumerate(YES_NO, start=2):
        ref.cell(row=i, column=6, value=c)
    ref.column_dimensions["A"].width = 22
    ref.column_dimensions["B"].width = 90
    ref.append([])
    ref.append([f"Rubric {RUBRIC_VERSION}. d_* columns are run minus reference. Positions (_m) are meters from the corner start."])

    last = len(items) + 1
    n_lab, n_dir = len(LABELS) + 1, len(DIRECTIONS) + 1
    lists = {
        "cause_1": f"=rubric!$A$2:$A${n_lab}",
        "cause_2": f"=rubric!$A$2:$A${n_lab}",
        "direction": f"=rubric!$D$2:$D${n_dir}",
        "needed_video": f"=rubric!$F$2:$F${len(YES_NO) + 1}",
    }
    cols = list(items.columns)
    for name, formula in lists.items():
        dv = DataValidation(type="list", formula1=formula, allow_blank=(name != "cause_1"))
        dv.error = "Pick a value from the list (see the rubric sheet)."
        ws.add_data_validation(dv)
        letter = get_column_letter(cols.index(name) + 1)
        dv.add(f"{letter}2:{letter}{last}")
    if spread is not None and len(spread):
        sp = wb.create_sheet("spread")
        sp.append(["Normal variation of each input on your clean laps (2x spread). "
                   "An input 'differs clearly' only if its d_ value is bigger than this."])
        sp.append(list(spread.columns))
        for r in spread.itertuples(index=False):
            sp.append([None if (isinstance(v, float) and v != v) else v for v in r])
        for j, name in enumerate(spread.columns, start=1):
            sp.cell(row=2, column=j).font = Font(bold=True)
            sp.column_dimensions[get_column_letter(j)].width = max(10, len(name) + 2)
    wb.save(path)


def read_sheet(path: Path) -> pd.DataFrame:
    if Path(path).suffix == ".csv":
        return fix_sheet_corners(pd.read_csv(path, keep_default_na=False, na_values=[""]), Path(path))
    return pd.read_excel(path, sheet_name="label")
