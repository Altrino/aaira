"""Build the pilot labeling sheet from one session of laps.

    python app/make_label_sheets.py laps/my_session            (default: --reference corner_best)
    python app/make_label_sheets.py laps/my_session tracks/my_track.json --reference best_lap
    python app/make_label_sheets.py laps/my_session tracks/my_track.json --reference stitched
    python app/make_label_sheets.py laps/my_session tracks/my_track.json --reference external \
        --ref-lap laps/pro/pro_lap01.csv

What it does, in order:
 1. Puts every lap on a 1 m distance grid so laps line up meter by meter.
 2. Corners run brake to brake: from 30 m before a corner's brake or lift point to the
    next corner's, so exits and the straight after count to the corner they come out of.
    Picks the reference:
      corner_best  each corner's fastest clean run (default; a loss is never negative)
      best_lap  the fastest whole lap (what you need to do it every lap)
      stitched  the fastest run of each complex from any lap (your optimal lap)
      external  one lap you supply, e.g. a fast Garage 61 or pro lap. A lap read from video
                carries <lap>.source.json with its measured error (lap_tools.lap_source)
 3. Measures noise per corner: how much its time varies across your clean laps.
    The gate is 2x that spread, at least 0.02 s. Losses under the gate are noise.
    Obvious mistakes (corners an incident spoiled, or runs slower than typical by more than
    max(0.3 s, 5x spread)) are left out of the baseline and tagged obvious_mistake=yes.
    Each run gets a size from its loss vs the reference: easy_win > 0.3 s,
    medium 0.1-0.3 s, fine_tune < 0.1 s. The 30-item sheet takes about a third of each.
 4. For every lap and corner, computes the input features (lap_tools.corner_features)
    for the run and the reference, and their difference (run minus reference).
 5. Writes:
      <session>_all_runs_<ref>.csv    every corner run, with blank label columns
      <session>_label_30_<ref>.csv    30 items to label now, about a third per size
    (in pilot\\<session> unless --out is given)
      <session>_noise_report.csv      typical time, spread, gate per corner
      <session>_corners_<ref>.json    corner positions, references, spreads, grip limit (for label_app.py)
      <session>_grip_by_corner.csv    how much of the car's grip a typical clean run uses, per corner

 Grip use: the car's limit is the most grip your clean laps showed at each speed and direction
 (braking, cornering, accelerating), per corner, since camber and elevation change the grip there.
 Every corner run gets grip used on entry and exit and in its weakest 20 m, as % of its corner's
 limit. It is your own best grip, not the car's true limit. grip_by_corner.csv compares corners
 against the whole-track limit instead.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

import numpy as np
import pandas as pd

from lap_tools import (TOO_CLOSE_X, lap_source, time_error, normal_spread, grip_limit, grip_limits_by_corner, staged_done, reset_jumps, too_fast, corner_features, lap_offtrack_kind, offtrack_policy, off_stretches, spoiled, clean_times, without_g, excluded_laps, gap_features, lap_time, line_features, load_context, load_lap,
                    load_laps, load_track, resample_by_distance, segment, segment_time)
from plot_run_vs_reference import plot_item
from excel_sheet import write_sheet

MIN_GATE_S = 0.02
CLEAN_WITHIN = 0.015   # a lap is "clean" if within 1.5% of the fastest lap


def clean_laps(laps: dict, bad: dict | None = None) -> list[str]:
    return clean_times({k: lap_time(v) for k, v in laps.items()}, laps, bad or {}, CLEAN_WITHIN)


def fine_at(laps: dict, bad: dict, span: dict) -> dict:
    """The laps no off or incident spoiled at this corner or section (all of them if that leaves none)."""
    return {k: v for k, v in laps.items() if not spoiled(bad.get(k), span["start_m"], span["end_m"])} or laps


# Size of a run's loss vs the corner's reference, so labeling covers the full range.
SIZES = ["easy_win", "medium", "fine_tune"]


def size_of(loss_s: float) -> str:
    """easy_win > 0.3 s, medium 0.1-0.3 s, fine_tune < 0.1 s."""
    return "easy_win" if loss_s > 0.3 else "medium" if loss_s >= 0.1 else "fine_tune"


MISTAKE_MIN_S = 0.3      # a run this much slower than typical (or 5x the spread) is an obvious mistake
MISTAKE_SPREADS = 5


def _median_spread(ts: np.ndarray) -> tuple[float, float]:
    med = float(np.median(ts))
    return med, 1.4826 * float(np.median(np.abs(ts - med)))


def noise_by_corner(laps: dict, track: dict, base: dict, bad_at: dict | None = None) -> tuple[pd.DataFrame, set]:
    """Per corner: the typical (median) time and the lap-to-lap spread of your clean runs,
    and the gate = 2x spread (at least 0.02 s). A run counts as a real loss only if it is
    slower than the typical run by more than the gate.
    Obvious mistakes: runs slower than typical by more than max(0.3 s, 5x spread). They are
    left out of the typical time and spread (then recomputed), and tagged in the sheets.
    `base` = laps allowed in the baseline; `bad_at` = where offs and incidents spoiled a lap
    (those runs are obvious mistakes, the lap's other corners count). Staged experiment laps are outside `base` but are
    not mistakes: they are tagged by their own columns. Returns the report and the
    set of (lap, corner) runs that are obvious mistakes."""
    bad_at = bad_at or {}
    clean = clean_laps(base, bad_at)
    rows, mistakes, fewest = [], set(), len(clean)
    for cx in track["complexes"]:
        for c in cx["corners"]:
            t = {k: segment_time(laps[k], c["start_m"], c["end_m"]) for k in laps}
            hurt = {k for k in laps if spoiled(bad_at.get(k), c["start_m"], c["end_m"])}
            here = [k for k in clean if k not in hurt]
            fewest = min(fewest, len(here))
            ts = np.array([t[k] for k in here or clean])
            if not len(ts):
                continue
            med, mad = _median_spread(ts)
            limit = max(MISTAKE_MIN_S, MISTAKE_SPREADS * mad)
            bad = {k for k in laps if k in hurt or t[k] - med > limit}
            keep = np.array([t[k] for k in here if k not in bad])
            if len(keep) >= 3 and len(keep) < len(ts):
                med, mad = _median_spread(keep)      # baseline without the mistakes
            mistakes |= {(k, c["name"]) for k in bad}
            rows.append({
                "complex": cx["name"], "corner": c["name"], "clean_runs": len(keep),
                "best_s": round(float(keep.min() if len(keep) else ts.min()), 3),
                "median_s": round(med, 3), "spread_s": round(mad, 3),
                "gate_s": round(max(MIN_GATE_S, 2 * mad), 3),
                "obvious_mistakes": sum(1 for k in laps if k in base and (k, c["name"]) in mistakes),
            })
    if fewest < 8:
        print(f"WARNING: only {fewest} clean laps at the corner with the fewest. Noise estimates need about 8 or more.")
    return pd.DataFrame(rows), mistakes


def pick_references(laps: dict, track: dict, kind: str, ext_lap: pd.DataFrame | None, bad_at: dict | None = None):
    """Return {complex name: (reference lap id, lap data)}; with corner_best also
    {("corner", corner name): (lap id, lap data)} = that corner's fastest baseline run.
    A lap with an off or incident is never the reference where it was spoiled."""
    refs, bad_at = {}, bad_at or {}
    if kind == "corner_best":
        for cx in track["complexes"]:
            for c in cx["corners"]:
                k = min(fine_at(laps, bad_at, c), key=lambda k: segment_time(laps[k], c["start_m"], c["end_m"]))
                refs[("corner", c["name"])] = (k, laps[k])
        kind = "stitched"                 # sections compare against their own fastest run
    if kind == "best_lap":
        best = min([k for k in laps if k not in bad_at] or laps, key=lambda k: lap_time(laps[k]))
        return {cx["name"]: (best, laps[best]) for cx in track["complexes"]}
    if kind == "external":
        return {cx["name"]: ("external", ext_lap) for cx in track["complexes"]}
    for cx in track["complexes"]:   # stitched
        k = min(fine_at(laps, bad_at, cx), key=lambda k: segment_time(laps[k], cx["start_m"], cx["end_m"]))
        refs[cx["name"]] = (k, laps[k])
    return refs


def ref_for(refs: dict, cx: dict, c: dict):
    """The reference run for one corner: its own fastest run (corner_best), else the section's."""
    return refs.get(("corner", c["name"]), refs[cx["name"]])


def build_items(laps: dict, track: dict, refs: dict, noise: pd.DataFrame, ref_kind: str, context: dict,
                mistakes: set, limits: dict | None = None) -> pd.DataFrame:
    stats = {r.corner: r for r in noise.itertuples()}
    rows = []
    for lap_id, lap in laps.items():
        for cx in track["complexes"]:
            cx_ref = refs[cx["name"]][1]
            cx_delta = segment_time(lap, cx["start_m"], cx["end_m"]) - segment_time(cx_ref, cx["start_m"], cx["end_m"])
            for c in cx["corners"]:
                ref_id, ref = ref_for(refs, cx, c)
                if ref_id == lap_id:
                    continue  # the reference run itself has nothing to explain
                run_seg, ref_seg = segment(lap, c["start_m"], c["end_m"]), segment(ref, c["start_m"], c["end_m"])
                limit = (limits or {}).get(c["name"])     # this corner's own grip limit
                run_f, ref_f = corner_features(run_seg, limit), corner_features(ref_seg, limit)
                line_f = line_features(run_seg, ref_seg, ref_f["apex_m"])   # "apex" = slowest point here
                row = {
                    "lap": lap_id,
                    "complex": cx["name"],
                    "corner": c["name"],
                    "reference": f"{ref_kind}:{ref_id}",
                    "ref_lap": ref_id,
                    "complex_delta_s": round(cx_delta, 3),
                    "corner_vs_median_s": round(segment_time(lap, c["start_m"], c["end_m"]) - stats[c["name"]].median_s, 3),
                    "gate_s": stats[c["name"]].gate_s,
                    "over_gate": bool(segment_time(lap, c["start_m"], c["end_m"]) - stats[c["name"]].median_s > stats[c["name"]].gate_s),
                    "obvious_mistake": "yes" if (lap_id, c["name"]) in mistakes else "no",
                    "corner_delta_s": round(
                        segment_time(lap, c["start_m"], c["end_m"]) - segment_time(ref, c["start_m"], c["end_m"]), 3),
                }
                row["size"] = size_of(row["corner_delta_s"])
                for k in run_f:
                    row[f"d_{k}"] = _round(run_f[k] - ref_f[k])
                for k, v in line_f.items():        # already run vs reference
                    row[f"d_{k}"] = _round(v)
                row.update(gap_features(lap, ref, c["start_m"], c["end_m"], ref_f["apex_m"]))
                offs = [f'{e["surface"]} {(e.get("duration_s") or 0):.1f} s' for e in context.get(lap_id, {}).get("offtracks", [])
                        if e["start_m"] <= c["end_m"] and e["end_m"] >= c["start_m"]]
                row["offtrack_here"] = ", ".join(offs)
                for k, v in context.get(lap_id, {}).items():
                    if k.endswith("_start") or k == "fuel_used":
                        row[f"ctx_{k}"] = v
                for k in ["min_kmh", "apex_m", "brake_on_m", "throttle_on_m",
                          "grip_entry_pct", "grip_exit_pct", "grip_low_m", "grip_low_pct"]:
                    if k not in run_f:
                        continue
                    row[f"run_{k}"] = _round(run_f[k])
                    row[f"ref_{k}"] = _round(ref_f[k])
                rows.append(row)
    items = pd.DataFrame(rows)
    # Stable id: same lap + corner + reference type always gets the same id, whatever else changes.
    items.insert(0, "item_id", [f"{r.lap}|{r.corner}|{ref_kind}" for r in items.itertuples()])
    return items


def _round(x):
    return round(float(x), 2) if x is not None and not (isinstance(x, float) and np.isnan(x)) else None


def staged_items(items: pd.DataFrame) -> pd.DataFrame:
    """Runs where a staged mistake was asked for: the corner itself, or every corner of the section."""
    if "experiment_corner" not in items:
        return items.iloc[0:0]
    return items[items["experiment_cause"].fillna("").astype(str) != ""]   # filled only where it applied


def clear_of_video_error(items: pd.DataFrame, source: dict) -> pd.DataFrame:
    """Runs worth labeling against a lap read from video: the time gap must beat the video's own
    error (TOO_CLOSE_X times it), or the label would explain noise. Telemetry references: all runs."""
    if source.get("source") != "video":
        return items
    keep = items["corner_delta_s"].abs() > TOO_CLOSE_X * time_error(source)
    if (~keep).any():
        print(f"{int((~keep).sum())} runs are too close to the video lap to tell apart: left out of the label sheet.")
    return items[keep]


def pick_pilot(items: pd.DataFrame, n: int = 30, seed: int = 7) -> pd.DataFrame:
    """Stratified by size so every tier shows up (about a third each where possible):
    easy_win, medium, fine_tune. Inside a tier, over-gate runs first, spread across corners.
    Obvious mistakes are in the pool: they are easy wins to label, just not in the baseline."""
    rng = np.random.default_rng(seed)
    forced = staged_items(items).head(n // 2)   # staged mistakes always go in: they are dev-set truth
    items = items.drop(forced.index)
    n -= len(forced)
    if len(forced):
        print(f"Label sheet includes {len(forced)} staged-mistake runs.")

    def ordered(tier: pd.DataFrame) -> list:
        out = []
        for part in (tier[tier["over_gate"]], tier[~tier["over_gate"]]):
            groups = [g.sample(frac=1, random_state=int(rng.integers(1_000_000_000)))
                      for _, g in part.groupby(["complex", "corner"])]
            i = 0
            while any(i < len(g) for g in groups):   # round-robin: no single corner dominates
                out += [g.iloc[i] for g in groups if i < len(g)]
                i += 1
        return out

    pools = {t: ordered(items[items["size"] == t]) for t in SIZES}
    quota = {t: n // len(SIZES) + (1 if i < n % len(SIZES) else 0) for i, t in enumerate(SIZES)}
    picked = {t: pools[t][:quota[t]] for t in SIZES}
    spare = n - sum(len(v) for v in picked.values())
    for t in SIZES:                                    # a short tier is filled from the others, in order
        extra = pools[t][len(picked[t]):len(picked[t]) + spare]
        picked[t] += extra
        spare -= len(extra)
    counts = ", ".join(f"{t} {len(picked[t])}" for t in SIZES)
    print(f"Label sheet by size: {counts}.")
    if any(len(picked[t]) < quota[t] for t in SIZES):
        print("Note: some sizes are short. Drive more laps, or stage some mistakes, to fill them.")
    pilot = pd.concat([forced, pd.DataFrame([r for t in SIZES for r in picked[t]])])
    return pilot.sample(frac=1, random_state=seed)  # shuffle so order gives nothing away


SPREAD_FEATURES = ["brake_on_m", "peak_brake", "brake_release_m", "min_kmh", "apex_m", "steer_peak_deg",
                   "coast_m", "throttle_on_m", "full_throttle_m", "min_throttle", "lift_m", "gear_apex",
                   "grip_entry_pct", "grip_exit_pct"]


def input_spread(laps: dict, track: dict, limits: dict | None = None, bad_at: dict | None = None) -> pd.DataFrame:
    """Normal lap-to-lap spread of each input, per corner, over clean laps.
    Same definition as the labeling screen and the live recap (variance_settings.json)."""
    bad_at = bad_at or {}
    clean = {k: laps[k] for k in clean_laps(laps, bad_at)}
    rows = []
    for cx in track["complexes"]:
        for c in cx["corners"]:
            feats = pd.DataFrame([corner_features(segment(laps[k], c["start_m"], c["end_m"]), (limits or {}).get(c["name"]))
                                  for k in fine_at(clean, bad_at, c)])
            row = {"complex": cx["name"], "corner": c["name"]}
            for f in SPREAD_FEATURES:
                v = feats[f].dropna() if f in feats else pd.Series(dtype=float)
                sp = normal_spread(v.tolist())
                row[f] = None if sp is None else round(sp, 2)
            rows.append(row)
    return pd.DataFrame(rows)


def grip_by_corner(laps: dict, track: dict, limit: dict, bad_at: dict | None = None) -> pd.DataFrame:
    """Per corner: how much of the WHOLE-TRACK grip limit your typical clean run uses (median),
    on entry, on exit and in its weakest 20 m. Low numbers can mean grip you leave unused even
    in your best lap, but also an off-camber corner or a crest (and high ones banking or a
    compression), so read them with the track in mind. Compares with your own best grip, not
    the car's true limit; on exits onto straights the engine, not the tires, can be the limit.
    The per-run grip columns in the sheets use each corner's own limit instead."""
    if not limit:
        return pd.DataFrame()
    bad_at = bad_at or {}
    clean = {k: laps[k] for k in clean_laps(laps, bad_at)}
    rows = []
    for cx in track["complexes"]:
        for c in cx["corners"]:
            feats = pd.DataFrame([corner_features(segment(laps[k], c["start_m"], c["end_m"]), limit) for k in fine_at(clean, bad_at, c)])
            if feats.empty:
                continue
            rows.append({"corner": c["name"], "runs": len(feats),
                         **{k: _round(feats[k].median()) for k in ["grip_entry_pct", "grip_exit_pct", "grip_low_pct", "grip_low_m"]}})
    return pd.DataFrame(rows)


STEER_TURNING_DEG = 10.0   # |steering| above this counts as still turning


def corner_spans(lap) -> list[tuple[int, int]]:
    """Corners on one lap: each braking or lift zone, stretched to where the steering
    straightens, then split where the steering swaps side (chicanes, esses)."""
    from suggest_corners import slow_zones
    st = np.convolve(lap["steer"].values, np.ones(9) / 9, "same")
    turning = np.abs(st) > STEER_TURNING_DEG
    spans = []
    for a, b in slow_zones(lap):
        e = b
        while e + 1 < len(st) and turning[e + 1] and e - b < 300:
            e += 1
        cut = a
        # split at a side swap that has real turning on both sides
        sign = np.sign(st[a:e + 1]) * turning[a:e + 1]
        last, last_i = 0, a
        for j, sg in enumerate(sign):
            if sg != 0:
                if last != 0 and sg != last and a + j - cut >= 40:
                    mid = (last_i + a + j) // 2
                    spans.append((cut, mid))
                    cut = mid
                last, last_i = sg, a + j
        spans.append((cut, e))
    if spans:  # merge overlaps from back-to-back zones
        spans.sort()
        merged = [list(spans[0])]
        for x, y in spans[1:]:
            if x < merged[-1][1]:
                merged[-1][1] = max(merged[-1][1], y)
            else:
                merged.append([x, y])
        spans = [tuple(m) for m in merged]
    return spans


def auto_track(laps: dict, folder: Path, as_before: bool = False) -> dict:
    """No track file: complexes = iRacing's sectors (sectors.json from the logger, else 10 equal),
    corners = braking or lift zones found on the fastest lap."""
    from suggest_corners import slow_zones
    best = laps[min(laps, key=lambda k: lap_time(laps[k]))]
    d = best["dist"].values
    length = float(d[-1])
    p = Path(folder) / "sectors.json"
    known = json.loads(p.read_text()).get("start_pct") if p.exists() else None      # an imported session may only have the length
    pcts = known or [i / 10 for i in range(10)]
    edges = [pc * length for pc in pcts] + [length]
    complexes = [{"name": f"S{i + 1}", "start_m": int(edges[i]), "end_m": int(edges[i + 1]), "corners": []}
                 for i in range(len(pcts))]
    from track_turns import iracing_turns, official_turns, track_id_of
    turns, confirmed = official_turns(track_id_of(folder), iracing_turns(folder), as_before)
    spans = []                            # (start_m, end_m) of each braking or lift zone
    for a, b in corner_spans(best):
        start, end = d[a] - 30, d[b] + 20
        if end - start >= 20:
            spans.append((float(max(start, 0)), float(min(end, length))))
    corners = brake_to_brake(name_corners(spans, turns, length), best, length)
    for c in corners:
        onset = c["start_m"] + LEAD_M         # a corner belongs to the sector its braking starts in
        cx = next((x for x in complexes if x["start_m"] <= onset < x["end_m"]), complexes[-1])
        cx["corners"].append(c)
    complexes = [c for c in complexes if c["corners"]]
    for cx in complexes:                  # a section = its corners, end to end
        cx["start_m"], cx["end_m"] = cx["corners"][0]["start_m"], cx["corners"][-1]["end_m"]
    print(f"No track file: using {len(complexes)} sectors with corners "
          f"({'iRacing sectors' if known else '10 equal sectors'}), "
          + ("official turn numbers." if confirmed else "turn numbers NOT CONFIRMED: corners are counted in track order (T1, T2...)."))
    return {"name": "auto", "complexes": complexes, "turns_confirmed": confirmed, "as_before": as_before}


LEAD_M = 30          # a corner starts this far before its brake or lift point
SLOW_GAP_M = 10      # brake released for less than this still counts as one braking zone
MIN_CORNER_M = 60    # a corner starting closer than this to the previous one shares its braking zone
BACK_ON = 0.5        # two corners are one if the throttle never got past this between them


def max_throttle_between(best, a: float, b: float) -> float:
    """Most throttle on the reference lap between a and b (m), off the brake (a downshift
    blip while braking is not being back on the throttle)."""
    d = best["dist"].values
    m = (d >= a) & (d <= b) & (best["brake"].values <= 0.1)
    return float(best["throttle"].values[m].max()) if m.any() else 0.0


def brake_to_brake(corners: list[dict], best, length: float) -> list[dict]:
    """Albert's rule: a corner runs from just before its braking point to the next braking
    point, so exit and the straight after it belong to the corner they come out of.
    Start = 30 m before the first brake or lift on the reference lap; end = where the next
    corner starts; the last corner ends at the line. A corner with no brake and no lift
    (flat) joins the corner before it (names joined, e.g. 'T5-T6')."""
    d = best["dist"].values
    slow = (best["brake"].values > 0.1) | (best["throttle"].values < 0.9)
    out = []
    for c in sorted(corners, key=lambda c: c["start_m"]):
        idx = np.nonzero((d >= c["start_m"]) & (d <= c["end_m"]) & slow)[0]
        seg = (d >= c["start_m"]) & (d <= c["end_m"])
        brakes = bool(seg.any() and best["brake"].values[seg].max() > 0.1)
        if len(idx) == 0 and out:                     # flat: part of the previous corner
            first = out[-1]["name"].split("-")[0]
            out[-1]["name"] = f"{first}-{c['name'].split('-')[-1]}"
            continue
        if len(idx):
            # walk back to where this braking or lift zone really began: the second half of a
            # chicane is found as its own turn, but its braking happened before it, so it
            # starts with the brake already on. Same zone = same corner (merged below).
            i = int(idx[0])
            braking = best["brake"].values > 0.1
            if braking[i]:              # only braking: partial throttle can run through several corners
                while i > 0 and braking[max(i - SLOW_GAP_M, 0):i].any():
                    i -= 1
            start = max(float(d[i]) - LEAD_M, 0.0)
        else:
            start = float(c["start_m"])
        # same braking zone as the one before, or never back on the throttle since it (a chicane:
        # Fuji's T5 braking runs straight into the right-hander, so it is one corner). Any real
        # throttle between them keeps linked turns apart (Sebring T3, T4, T5).
        if out and (start < out[-1]["start_m"] + MIN_CORNER_M
                    or max_throttle_between(best, out[-1]["start_m"] + 2 * LEAD_M, start + LEAD_M) < BACK_ON):
            out[-1]["name"] = f"{out[-1]['name'].split('-')[0]}-{c['name'].split('-')[-1]}"
            out[-1]["brakes"] = out[-1]["brakes"] or brakes
            continue
        out.append({"name": c["name"], "start_m": int(start), "brakes": brakes})  # brakes: fits staged mistakes
    for c, nxt in zip(out, out[1:] + [None]):
        c["end_m"] = int(nxt["start_m"]) if nxt else int(length)
    return out


def name_corners(spans: list[tuple[float, float]], turns: list[dict], length: float) -> list[dict]:
    """Corners named the way iRacing drivers know them.
    Official turns with a range (e.g. Lime Rock's T1-T2, Big Bend) are corners as they are.
    Official turns given as one point (Daytona's T1...T12) name the braking or lift zone
    they fall in; several in one zone become one corner ('T9-T11'); a point outside any
    zone (an easy flat kink) gets a short zone of its own. Without official turns, the
    zones are numbered T1, T2... in track order (the usual way drivers name turns)."""
    if not turns:
        return [{"name": f"T{i}", "start_m": int(a), "end_m": int(b)} for i, (a, b) in enumerate(spans, 1)]
    ranged = [t for t in turns if "start_pct" in t]
    if ranged:
        return [{"name": t["name"], "start_m": int(t["start_pct"] * length), "end_m": int(t["end_pct"] * length)}
                for t in sorted(ranged, key=lambda t: t["start_pct"])]
    out, used = [], set()
    for a, b in spans:
        inside = [t for t in turns if a - 30 <= t["pct"] * length <= b + 30 and t["name"] not in used]
        if not inside:
            continue
        used |= {t["name"] for t in inside}
        ends = [x for t in inside for x in t["name"].split("-")]
        name = ends[0] if len(ends) == 1 else f"{ends[0]}-{ends[-1]}"
        out.append({"name": name, "start_m": int(a), "end_m": int(b)})
    for t in turns:
        if t["name"] not in used:
            m = t["pct"] * length
            out.append({"name": t["name"], "start_m": int(max(m - 120, 0)), "end_m": int(min(m + 60, length))})
    return sorted(out, key=lambda c: c["start_m"])


def _corner(track: dict, cx_name: str, c_name: str) -> tuple[dict, dict]:
    cx = next(x for x in track["complexes"] if x["name"] == cx_name)
    return cx, next(c for c in cx["corners"] if c["name"] == c_name)


REPLAY_PREROLL_S = 3.0


def add_replay_times(items: pd.DataFrame, laps: dict, track: dict, folder: Path) -> None:
    """'replay' = "<session_num> <seconds>" for jump_to_replay.py, 3 s before the corner."""
    p = Path(folder) / "replay_index.json"
    if not p.exists():
        return
    index = json.loads(p.read_text())
    out = []
    for _, it in items.iterrows():
        anchor = index.get(it["lap"])
        if not anchor:
            out.append("")
            continue
        _, c = _corner(track, it["complex"], it["corner"])
        lap = laps[it["lap"]]
        t_in_lap = float(np.interp(c["start_m"], lap["dist"], lap["t"]))
        out.append(f'{anchor["session_num"]} {anchor["lap_start_s"] + t_in_lap - REPLAY_PREROLL_S:.1f}')
    items["replay"] = out


def add_plots(pilot: pd.DataFrame, laps: dict, track: dict, refs: dict, out: Path) -> None:
    """One comparison picture per pilot item, linked from the 'plot' column."""
    (out / "plots").mkdir(exist_ok=True)
    paths = []
    for _, it in pilot.iterrows():
        cx, c = _corner(track, it["complex"], it["corner"])
        _, ref = ref_for(refs, cx, c)
        rel = "plots/" + it["item_id"].replace("|", "_") + ".png"
        title = f'{it["item_id"]}: {it["lap"]}, {it["corner"]} in {it["complex"]} ({it["corner_delta_s"]:+.3f} s) vs {it["reference"]}'
        plot_item(laps[it["lap"]], ref, cx["start_m"], cx["end_m"], c["start_m"], c["end_m"], title, out / rel)
        paths.append(rel)
    pilot["plot"] = paths


def save_corners(track: dict, refs: dict, spread: pd.DataFrame, args, path: Path, limit: dict | None = None,
                 climits: dict | None = None) -> None:
    """Where each corner is, which lap is its reference, and each input's normal spread,
    so the labeling app (label_app.py) shows exactly what the sheet measured."""
    sp = {r["corner"]: {k: v for k, v in r.items() if k in SPREAD_FEATURES and v == v and v is not None}
          for r in spread.to_dict("records")}
    out = {"reference": args.reference, "turns_corrected": True,
           # as_before: made before the track's numbers were checked, and keeps the ones it has
           **({"as_before": True} if track.get("as_before") else
              {"turns_confirmed": track["turns_confirmed"]} if "turns_confirmed" in track else {}),
           "laps_folder": str(args.laps.resolve()),
           "ref_lap_file": str(args.ref_lap.resolve()) if args.ref_lap else None,
           "ref_source": lap_source(args.ref_lap),     # telemetry, or video with its measured error
           "complexes": [{**cx, "ref_lap": refs[cx["name"]][0],
                          "corners": [{**c, "ref_lap": ref_for(refs, cx, c)[0]} for c in cx["corners"]]}
                         for cx in track["complexes"]],
           "spread": sp, "grip_limit": limit or {}, "grip_limit_by_corner": climits or {}}
    path.write_text(json.dumps(out, indent=2, default=str))


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("laps", type=Path)
    ap.add_argument("track", type=Path, nargs="?", help="optional hand-made track file; default: iRacing's sectors")
    ap.add_argument("--reference", choices=["corner_best", "best_lap", "stitched", "external"], default="corner_best")
    ap.add_argument("--ref-lap", type=Path, help="lap CSV for --reference external")
    ap.add_argument("--n", type=int, default=30)
    ap.add_argument("--track-id", help="iRacing track id for official turn names, e.g. 'daytona 2011 road' "
                                       "(only needed for old sessions recorded before Dec 15)")
    ap.add_argument("--out", type=Path, help="default: pilot\\<session folder name>")
    args = ap.parse_args()
    session = args.laps.resolve().name
    if args.track_id:                     # remembered for next time, so the logger and sheets agree
        sp = args.laps / "sectors.json"
        meta = json.loads(sp.read_text()) if sp.exists() else {}
        meta["track_id"] = args.track_id
        sp.write_text(json.dumps(meta, indent=2))
    args.out = args.out or Path("pilot") / session

    track = None if args.track is None else load_track(args.track)
    exps = json.loads((args.laps / "experiments.json").read_text()) if (args.laps / "experiments.json").exists() else {}
    skip = excluded_laps(args.laps) - set(exps)   # warm-up laps: dropped. Staged laps: kept as items (dev-set truth)
    raw = {k: v for k, v in load_laps(args.laps).items() if k not in skip}
    # Active resets: the car jumps along the track, so the lap time means nothing. Dropped
    # completely (not an item, never a reference). Backstop: laps far faster than usual.
    ctx0 = load_context(args.laps)
    resets = {k for k, v in raw.items() if ctx0.get(k, {}).get("reset") or reset_jumps(v)}
    resets |= too_fast({k: lap_time(v) for k, v in raw.items() if k not in resets})
    if resets:
        print(f"Left out {len(resets)} reset laps (active reset or impossible lap time): {', '.join(sorted(resets))}")
    laps = {k: resample_by_distance(v) for k, v in raw.items() if k not in resets}
    if track is None:
        made = [json.loads(p.read_text()) for p in args.out.glob(f"{session}_corners_*.json")]
        # a rebuilt sheet keeps the numbers its labels are filed under
        track = auto_track(laps, args.laps, as_before=any("turns_confirmed" not in m for m in made))
    if skip:
        print(f"Left out {len(skip)} warm-up laps: {', '.join(sorted(skip))}")
    ctx = load_context(args.laps)
    policy = offtrack_policy()
    kinds = {k: lap_offtrack_kind(ctx.get(k, {}), policy) for k in laps}
    bad_at = off_stretches(laps, ctx, policy)     # where an off or incident spoiled a lap: the rest of it counts
    staged = {k for k in laps if k in exps}
    if staged:
        print(f"{len(staged)} staged experiment laps: kept as items, left out of references and noise.")
    base = {k: v for k, v in laps.items() if k not in staged}
    for k, at in bad_at.items():
        names = [c["name"] for cx in track["complexes"] for c in cx["corners"] if spoiled(at, c["start_m"], c["end_m"])]
        print(f"{k}: incident, left out of references and noise at {', '.join(names) or 'no corner'}. Its other corners count.")
    tl = [k for k, v in kinds.items() if v == "track_limits"]
    if tl:
        print(f"{len(tl)} laps use track limits (short offs, policy {policy[0]}): treated as normal laps, tagged.")
    ext = resample_by_distance(load_lap(args.ref_lap)) if args.reference == "external" else None
    if args.reference == "external" and ext is None:
        raise SystemExit("--reference external needs --ref-lap")

    noise, mistakes = noise_by_corner(laps, track, base, bad_at)
    refs = pick_references(base, track, args.reference, ext, bad_at)
    grippy = {k: without_g(v, bad_at.get(k)) for k, v in base.items()}
    limit = grip_limit(grippy)   # the most grip the car showed in your clean laps, by speed and direction
    climits = grip_limits_by_corner(grippy, track, limit)   # the same per corner (camber, elevation)
    items = build_items(laps, track, refs, noise, args.reference, ctx, mistakes, climits)
    if items.empty:
        raise SystemExit(f"Only {len(laps)} counted lap(s) after warm-up: drive more laps, then run this again.")
    # Staged mistakes: what you were asked to do, and where: a corner (by its meters when the
    # logger saved them, else by name like T3) or a whole section (S3, older sessions).
    spans = {c["name"]: (c["start_m"], c["end_m"]) for cx in track["complexes"] for c in cx["corners"]}
    for lap_id, e in exps.items():       # did you actually do it? inferred when not known yet
        if lap_id in laps and "start_m" in e and e.get("done") is None:
            e["done"] = staged_done(laps[lap_id], list(fine_at(base, bad_at, e).values()), e["start_m"], e["end_m"], e["cause"],
                                    raw=raw.get(lap_id))
            print(f"Staged lap {lap_id}: {e['instruction']} -> {'done' if e['done'] else 'unknown (gap in the data)' if e['done'] is None else 'not seen in the telemetry'}")

    def staged_here(r) -> bool:
        e = exps.get(r.lap)
        if not e or e.get("done", True) is not True:   # only staged laps seen in the telemetry are known answers
            return False
        if "start_m" in e:
            a, b = spans[r.corner]
            mid = (e["start_m"] + e["end_m"]) / 2
            return a <= mid <= b
        return e.get("corner") in (r.corner, r.complex)

    here = [staged_here(r) for r in items.itertuples()]
    items["experiment_cause"] = [exps[r.lap]["cause"] if h else "" for r, h in zip(items.itertuples(), here)]
    items["experiment_corner"] = [exps[r.lap]["corner"] if h else "" for r, h in zip(items.itertuples(), here)]
    spread = input_spread(base, track, climits, bad_at)

    args.out.mkdir(parents=True, exist_ok=True)
    add_replay_times(items, laps, track, args.laps)
    source = lap_source(args.ref_lap)
    items["ref_source"] = source["source"]
    pilot = pick_pilot(clear_of_video_error(items, source), n=args.n)
    add_plots(pilot, laps, track, refs, args.out)
    noise.to_csv(args.out / f"{session}_noise_report.csv", index=False)
    write_sheet(items, args.out / f"{session}_all_runs_{args.reference}.csv", spread)
    write_sheet(pilot, spread=spread, path=args.out / f"{session}_label_{args.n}_{args.reference}.csv")
    save_corners(track, refs, spread, args, args.out / f"{session}_corners_{args.reference}.json", limit, climits)

    grip = grip_by_corner(base, track, limit, bad_at)
    if not grip.empty:
        grip.to_csv(args.out / f"{session}_grip_by_corner.csv", index=False)

    print(noise.to_string(index=False))
    if not grip.empty:
        print("\nGrip used (typical clean run, % of the most this car showed anywhere on track at that speed and direction;"
              "\n camber and elevation move these too):")
        print(grip.to_string(index=False))
    print(f"\n{len(laps)} laps, {len(items)} corner runs, {int(items['over_gate'].sum())} over the gate, "
          f"{int((items['obvious_mistake'] == 'yes').sum())} obvious mistakes (left out of the baseline).")
    print(f"Sheets written to {args.out}/")


if __name__ == "__main__":
    main()
