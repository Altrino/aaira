"""The AI Coach's kit: what it reads (facts per corner run), its prompt, and its score.

    .venv\\Scripts\\python app\\ai_coach.py prompt                 the full prompt: ai_coach_prompt.md + your golden examples
    .venv\\Scripts\\python app\\ai_coach.py inputs <item_ids.json>  one block of facts per run, your labels left out
    .venv\\Scripts\\python app\\ai_coach.py score <answers.jsonl>   the coach's answers against your labels

Output goes to pilot\\ai_coach\\ (your data, never in the repo). No AI is called here: paste or send the
prompt and the inputs to the model, and save one JSON answer per line, each with its item_id.

Facts come from the same code as the labeling screen (label_app.State.item), plus what the screen shows only
as a picture: the release read at 60/40/20% brake, where either pedal was pressed harder and by how much,
every lift, and the line's shape bend by bend (radius, where it is tightest, where it sits on the road).
Release: "brake fully off" often says the opposite of your label, because a light last touch hides that you
held real pressure for longer (Dec 23 label review).
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import numpy as np

APP = Path(__file__).resolve().parent
sys.path.insert(0, str(APP))
from excel_sheet import DIRECTIONS_BY_CAUSE, LABELS  # noqa: E402
from golden_examples import golden_items  # noqa: E402
from lap_tools import BRAKE_ZONE_GAP_M, FULL_THROTTLE, PEDAL_ON  # noqa: E402

PROMPT = APP / "ai_coach_prompt.md"
SETTINGS = APP / "ai_coach_settings.json"
RELEASE_LEVELS = (0.6, 0.4, 0.2)
MIN_ZONE_M = 6              # a brake touch shorter than this is not a braking zone
MEASURE_M = 1               # everything is measured on a point every meter; the table below shows fewer
TRACE_STEP_M = 20           # trace rows where both pedals are steady
TRACE_FINE_M = 6            # and where either lap is braking or on part throttle
BRAKE_DIFF = 0.05           # a stretch with this much more or less brake is named (his notes name 5% differences)
THROTTLE_DIFF = 0.15
STRETCH_MIN_M = 6           # a shorter stretch is a blip
LIFT_DEPTH = 0.10           # throttle eased this much after full throttle = a lift
YAW_SMOOTH = 17             # points (1 m each) averaged before reading a radius
BEND_YAW = 5                # deg/s: turning one way faster than this is a bend...
BEND_PEAK = 8               # ...if it gets at least this fast...
BEND_SHARE = 0.3            # ...and it starts and ends at this share of its own hardest turning
BEND_MIN_M = 20
STRAIGHT_RADIUS_M = 500     # above this the trace calls it straight
TRACE_NEAR_M = 60           # trace rows shown only this close to where either lap was off full throttle
GROW_M = 100                # the stretch where the gap grew most is this long


# ---------------------------------------------------------------- facts

def brake_zones(d: np.ndarray, b: np.ndarray) -> list[dict]:
    """Every braking zone in the corner: where it starts, its peak, where it drops below 60/40/20%, where it ends."""
    on = np.flatnonzero(b > PEDAL_ON)
    if not on.size:
        return []
    out = []
    for z in np.split(on, np.flatnonzero(np.diff(d[on]) > BRAKE_ZONE_GAP_M) + 1):
        if d[z[-1]] - d[z[0]] < MIN_ZONE_M:
            continue
        i = int(z[np.argmax(b[z])])
        levels = {}
        for x in RELEASE_LEVELS:
            above = z[b[z] >= x]
            levels[x] = float(d[above[-1]]) if above.size else None
        out.append({"on": float(d[z[0]]), "peak": float(b[i]), "peak_at": float(d[i]), "off": float(d[z[-1]]), **levels})
    return out


def pair_zones(run: list[dict], ref: list[dict]) -> list[tuple[dict | None, dict | None]]:
    """Match braking zones that overlap; a zone only one lap has stays alone."""
    pairs, used = [], set()
    for f in ref:
        hit = next((k for k, r in enumerate(run) if k not in used and r["on"] <= f["off"] and f["on"] <= r["off"]), None)
        if hit is not None:
            used.add(hit)
        pairs.append((run[hit] if hit is not None else None, f))
    pairs += [(r, None) for k, r in enumerate(run) if k not in used]
    return sorted(pairs, key=lambda p: min(z["on"] for z in p if z))


def _m(x: float, plus: str, minus: str) -> str:
    return "same" if abs(x) < 1 else f"{abs(x):.0f} m {plus if x > 0 else minus}"


def brake_lines(run: list[dict], ref: list[dict]) -> list[str]:
    out = []
    pairs = pair_zones(run, ref)
    for n, (r, f) in enumerate(pairs, 1):
        name = f"Braking zone {n}" if len(pairs) > 1 else "Brakes"
        if r is None or f is None:
            z, who = r or f, "you" if r else "the reference"
            out.append(f"- {name}: only {who} braked here ({z['on']:.0f}-{z['off']:.0f} m, peak {z['peak'] * 100:.0f}%).")
            continue
        release = ", ".join(f"below {x * 100:.0f}% {_m(r[x] - f[x], 'later', 'earlier')}" for x in RELEASE_LEVELS
                            if r[x] is not None and f[x] is not None)
        out.append(f"- {name}: brake point {_m(r['on'] - f['on'], 'later', 'earlier')} (at {r['on']:.0f} m); peak {r['peak'] * 100:.0f}% vs "
                   f"{f['peak'] * 100:.0f}%, reached {_m(r['peak_at'] - f['peak_at'], 'later', 'earlier')}; release: {release or 'n/a'}, "
                   f"fully off {_m(r['off'] - f['off'], 'later', 'earlier')}.")
    return out or ["- Brakes: neither run braked."]


def _runs(mask: np.ndarray) -> list[np.ndarray]:
    """Index groups where mask is true without a break."""
    on = np.flatnonzero(mask)
    return np.split(on, np.flatnonzero(np.diff(on) > 1) + 1) if on.size else []


def stretches(d: np.ndarray, run: np.ndarray, ref: np.ndarray, least: float) -> list[tuple[float, float, float]]:
    """(from, to, biggest difference) for every stretch where one lap pressed the pedal clearly harder."""
    out, diff = [], run - ref
    for sign in (1, -1):
        for z in _runs(sign * diff >= least):
            if d[z[-1]] - d[z[0]] >= STRETCH_MIN_M:
                out.append((float(d[z[0]]), float(d[z[-1]]), float(diff[z[np.argmax(np.abs(diff[z]))]])))
    return sorted(out)


def _late(m: float, loss_at: float | None) -> str:
    return " [after the loss starts]" if loss_at is not None and m > loss_at else ""


def _stretch_words(found: list[tuple[float, float, float]], pedal: str, loss_at: float | None) -> str:
    return "; ".join(f"{a:.0f}-{b:.0f} m {'more' if x > 0 else 'less'} {pedal} (up to {x * 100:+.0f}%){_late(a, loss_at)}" for a, b, x in found)


def pedal_shape(d: np.ndarray, run: dict, ref: dict, loss_at: float | None = None) -> list[str]:
    """Where the two brake traces and the two throttle traces part, how fast the brake built, and every lift."""
    out = []
    if max(run["brake"].max(), ref["brake"].max()) > PEDAL_ON:
        found = _stretch_words(stretches(d, run["brake"], ref["brake"], BRAKE_DIFF), "brake", loss_at)
        out.append(f"- Brake trace: {found or f'within {BRAKE_DIFF:.0%} all the way'}.")
    # throttle during braking is only a downshift blip
    off_brake = (run["brake"] <= PEDAL_ON) & (ref["brake"] <= PEDAL_ON)
    found = _stretch_words(stretches(d, np.where(off_brake, run["throttle"], 0), np.where(off_brake, ref["throttle"], 0), THROTTLE_DIFF), "throttle", loss_at)
    out.append(f"- Throttle trace (outside braking): {found or f'within {THROTTLE_DIFF:.0%} all the way'}.")
    lifts = {}
    for who, t in (("you", run), ("reference", ref)):
        lifts[who] = [f"{d[z[0]]:.0f}-{d[z[-1]]:.0f} m down to {t['throttle'][z].min() * 100:.0f}%{_late(d[z[0]], loss_at)}"
                      for z in _runs(t["throttle"] < 1 - LIFT_DEPTH)
                      if z[0] > 0 and d[z[-1]] - d[z[0]] >= STRETCH_MIN_M and t["brake"][z].max() <= PEDAL_ON]
    if any(lifts.values()):
        out.append("- Lifts without braking: " + "; ".join(f"{w} {', '.join(x) or 'none'}" for w, x in lifts.items()) + ".")
    return out


def smooth(x: np.ndarray, n: int = YAW_SMOOTH) -> np.ndarray:
    pad = np.pad(np.nan_to_num(x), n // 2, mode="edge")
    return np.convolve(pad, np.ones(n) / n, "valid")


def radius(speed_kmh: np.ndarray, yaw_dps: np.ndarray) -> np.ndarray:
    """The radius the car is driving, in meters, from speed and turning rate."""
    return (speed_kmh / 3.6) / np.maximum(np.radians(np.abs(yaw_dps)), 1e-3)


def bends(d: np.ndarray, yaw: np.ndarray) -> list[tuple[int, np.ndarray]]:
    """Each bend as (turn direction, its points), split where the car changes direction."""
    found = []
    for s in (1, -1):
        for z in _runs(s * yaw >= BEND_YAW):
            peak = np.abs(yaw[z]).max()
            hard = z[np.abs(yaw[z]) >= BEND_SHARE * peak]
            z = np.arange(hard[0], hard[-1] + 1)
            if peak >= BEND_PEAK and d[z[-1]] - d[z[0]] >= BEND_MIN_M:
                found.append((s, z))
    return sorted(found, key=lambda x: x[1][0])


def line_shape(d: np.ndarray, run: dict, ref: dict, line: np.ndarray, loss_at: float | None = None) -> list[str]:
    """Each bend of the reference against yours: when you turned, how sharp, and where you were on the road."""
    yr, yf = smooth(run["yaw_rate"]), smooth(ref["yaw_rate"])
    rr, rf = radius(run["speed"], yr), radius(ref["speed"], yf)
    mine, out = bends(d, yr), []
    theirs = bends(d, yf)
    for n, (s, f) in enumerate(theirs, 1):
        name = f"Line shape, bend {n}" if len(theirs) > 1 else "Line shape"
        hit = max((z for t, z in mine if t == s), key=lambda z: np.intersect1d(z, f).size, default=None)
        if hit is None or not np.intersect1d(hit, f).size:
            out.append(f"- {name} ({d[f[0]]:.0f}-{d[f[-1]]:.0f} m): your car did not turn here the way the reference did.")
            continue
        kr, kf = hit[np.argmin(rr[hit])], f[np.argmin(rf[f])]
        a, b = rr[kr], rf[kf]
        sharp = "same radius" if abs(a / b - 1) < 0.05 else "sharper" if a < b else "rounder"
        where = [f"{w} {line_words(None if np.isnan(line[k]) else float(line[k]))}" for w, k in (("start", f[0]), ("tightest point", kf), ("end", f[-1]))]
        out.append(f"- {name} ({d[f[0]]:.0f}-{d[f[-1]]:.0f} m){_late(d[f[0]], loss_at)}: tightest radius {a:.0f} m vs {b:.0f} m ({sharp}), "
                   f"{_m(d[kr] - d[kf], 'later', 'earlier')}; started turning {_m(d[hit[0]] - d[f[0]], 'later', 'earlier')}, "
                   f"straight again {_m(d[hit[-1]] - d[f[-1]], 'later', 'earlier')}; on the road: {', '.join(where)}.")
    return out


def line_words(x: float | None) -> str:
    return "n/a" if x is None else "same" if abs(x) < 0.3 else f"{abs(x):.1f} m {'tighter' if x > 0 else 'wider'}"


def line_facts(t: dict, a: float, b: float, stops: list[tuple[str, float | None]]) -> str:
    """Your line against the reference at each stage of the corner, and its two extremes."""
    if not t.get("line"):
        return "- Line: no GPS."
    at = [(d, x) for d, x in zip(t["dist"], t["line"]) if a <= d <= b and x is not None]
    if not at:
        return "- Line: no GPS."
    near = lambda m: min(at, key=lambda p: abs(p[0] - m))[1]
    wide, tight = min(at, key=lambda p: p[1]), max(at, key=lambda p: p[1])
    parts = [f"{n} {line_words(near(m))}" for n, m in stops if m is not None and a <= m <= b]
    ext = [f"{line_words(x)} at {d} m" for d, x in sorted((wide, tight)) if abs(x) >= 0.3]
    return "- Line (against the reference): " + ", ".join(parts) + ("; extremes: " + ", ".join(ext) if ext else "") + "."


def facts(item: dict) -> str:
    """Everything the coach reads about one run. Positions are track meters, like the labeling charts."""
    info, c, t = item["info"], item["corner"], item["traces"]
    a, b = c["start_m"], c["end_m"]
    F = {f["key"]: f for f in item["features"]}
    d = np.array(t["dist"], dtype=float)
    inside = (d >= a) & (d <= b)
    col = lambda who, k: np.array([np.nan if x is None else x for x in t[who][k]], dtype=float)
    zones = {w: brake_zones(d[inside], col(w, "brake")[inside]) for w in ("run", "ref")}
    ref_at = lambda k: a + F[k]["ref"] if k in F and F[k]["ref"] is not None else None
    mark = lambda k: " (outside usual)" if F[k]["clear"] else ""
    words = lambda k: F[k]["label"].lower() + " same" if F[k]["says"] == "same" else F[k]["says"] + mark(k)
    said = lambda *keys: ", ".join(words(k) for k in keys if k in F)

    grows = info.get("gap_grows_at_m")
    loss_at = None if grows is None else a + grows

    out = [f"Session: {info['session']}. Corner {info['corner']}, {a}-{b} m (its braking zone to the next).",
           f"Lost {info['corner_delta_s']} s to the reference (fastest run of this corner). Against your typical run: {info['corner_vs_median_s']} s."
           + (f" Off track: {info['offtrack_here']}." if info.get("offtrack_here") else ""),
           "Loss starts: " + (f"{loss_at:.0f} m (a quarter of the loss is there). The cause is before this point." if loss_at is not None else "no clear point."),
           "Time lost by part: " + ", ".join(f"{p['name']} {a + p['from_m']}-{a + p['to_m']} m {p['s']:+.3f} s" for p in item["phases"]) + ".",
           *brake_lines(zones["run"], zones["ref"])]
    if not zones["run"] and not zones["ref"]:
        out.append(f"- Lift: {said('throttle_off_m', 'lift_m', 'min_throttle')}.")
    elif "throttle_off_m" in F:
        out.append(f"- Off throttle before braking: {said('throttle_off_m')}.")
    out += [f"- Speed: {said('entry_kmh', 'min_kmh', 'apex_m', 'exit_kmh')}.",
            f"- Throttle: {said('coast_m', 'throttle_on_m', 'full_throttle_m', 'throttle_lift')}.",
            line_facts(t, a, b, [("at the brakes", zones["ref"][0]["on"] if zones["ref"] else None), ("turn-in", ref_at("turn_in_m")),
                                 ("where the loss starts", loss_at), ("slowest point", ref_at("apex_m")), ("full throttle", ref_at("full_throttle_m"))]),
            f"- Turning: {said('turn_in_m', 'steer_peak_deg', 'yaw_peak_dps', 'steer_corrections')}."]
    seg = {w: {k: np.nan_to_num(col(w, k)[inside]) for k in ("brake", "throttle", "speed", "yaw_rate")} for w in ("run", "ref")}
    out += pedal_shape(d[inside], seg["run"], seg["ref"], loss_at)
    if t.get("line"):
        gap_m = np.array([np.nan if x is None else x for x in t["line"]], dtype=float)
        out += line_shape(d[inside], seg["run"], seg["ref"], gap_m[inside], loss_at)
    for flag, name in (("abs", "ABS on"), ("grip", "wheelspin or slide on throttle (estimated)")):
        if t["run"].get(flag) and t["ref"].get(flag):
            n = [int(MEASURE_M * np.nansum(col(w, flag)[inside])) for w in ("run", "ref")]
            if max(n) >= 6:
                out.append(f"- {name}: {n[0]} m vs {n[1]} m.")

    grid = np.arange(a, b + 1, 10)
    gap = np.interp(grid, d, t["gap"])
    grew = [(np.interp(min(m + GROW_M, b), grid, gap) - g, int(m)) for m, g in zip(grid, gap) if m + GROW_M <= b]
    if grew:
        g, m = max(grew)
        out.insert(4, f"Gap grew most at {m}-{m + GROW_M} m ({g:+.3f} s).")
    out.append("m | km/h you/ref | brake % | throttle % (while braking: only downshift blips) | steer deg | yaw deg/s | radius m | line m (+ = closer to the inside) | time behind s")
    cols = {k: (col("run", k), col("ref", k)) for k in ("speed", "brake", "throttle", "steer", "yaw_rate")}
    arc = [radius(cols["speed"][i], smooth(cols["yaw_rate"][i])) for i in (0, 1)]
    busy = d[inside & np.any([(col(w, "brake") > PEDAL_ON) | (col(w, "throttle") < FULL_THROTTLE) for w in ("run", "ref")], axis=0)]
    start = max(a - TRACE_STEP_M, d[0])
    base = float(np.interp(a, d, t["gap"]))
    last = -np.inf
    for m in np.arange(start, b + 1, MEASURE_M):
        near = float(np.abs(busy - m).min()) if busy.size else np.inf
        if m - last < (TRACE_FINE_M if near <= 2 else TRACE_STEP_M) or (m > a and near > TRACE_NEAR_M):
            continue
        last = m
        k = int(np.argmin(np.abs(d - m)))
        pair = lambda name, scale=1: "/".join(f"{x[k] * scale:.0f}" for x in cols[name])
        arcs = "/".join("-" if x[k] > STRAIGHT_RADIUS_M else f"{x[k]:.0f}" for x in arc)
        ln = t["line"][k] if t.get("line") else None
        out.append(f"{d[k]:.0f} | {pair('speed')} | {pair('brake', 100)} | {pair('throttle', 100)} | {pair('steer')} | {pair('yaw_rate')} | {arcs} | "
                   f"{'' if ln is None else f'{ln:+.1f}'} | {t['gap'][k] - base:+.3f}")
    return "\n".join(out)


# ---------------------------------------------------------------- prompt

def answer_of(labels: dict) -> dict:
    """A label in the shape the coach must answer in: the four evidence fields split out."""
    parts = {}
    for piece in str(labels.get("evidence", "")).split(" | "):
        name, _, text = piece.partition(": ")
        if text and name in ("First fault", "So", "Ruled out", "Fast run did"):
            parts[name] = text
        elif piece.strip():
            parts["First fault"] = piece.strip()
    return {"cause_1": labels["cause_1"], "direction": labels.get("direction") or "n/a", "cause_2": labels.get("cause_2") or "none",
            "first_fault": parts.get("First fault", ""), "so": parts.get("So", ""),
            "ruled_out": parts.get("Ruled out", ""), "fast_run_did": parts.get("Fast run did", "")}


def rubric_text() -> str:
    return "\n".join(f"- {k} ({'/'.join(DIRECTIONS_BY_CAUSE[k])}): {v}" for k, v in LABELS.items())


def build_prompt(state) -> str:
    """The prompt template with the live rubric and every golden example filled in."""
    shots, skip = [], json.loads(SETTINGS.read_text(encoding="utf-8"))["skip_examples"]
    for g in golden_items(state.root):
        if g["item_id"] in skip:
            continue
        try:
            d = state.item(g["sheet"], g["index"], MEASURE_M)
        except OSError as e:      # its lap files are gone: leave that example out, but say so
            print(f"Left out {g['item_id']}: {e}")
            continue
        ref = " The reference is a pro's lap read from video, so small differences are unsure." if g.get("pro") else ""
        shots.append(f"### Example {len(shots) + 1}{ref}\n{facts(d)}\n\nAnswer: {json.dumps(answer_of(g['labels']))}\nWhy it teaches: {g['why']}")
    return PROMPT.read_text(encoding="utf-8").replace("{{RUBRIC}}", rubric_text()).replace("{{EXAMPLES}}", "\n\n".join(shots))


# ---------------------------------------------------------------- score

def wilson(k: int, n: int, z: float = 1.96) -> tuple[float, float]:
    """95% range for k right out of n."""
    if not n:
        return 0.0, 1.0
    p, q = k / n, z * z / n
    mid, half = (p + q / 2) / (1 + q), z / (1 + q) * (p * (1 - p) / n + q / (4 * n)) ** 0.5
    return mid - half, mid + half


def score(rows: list[tuple[dict, dict]]) -> dict:
    """(his label, the coach's answer) pairs -> counts. Either cause = the two answers share a cause."""
    causes = lambda x: {c for c in (x.get("cause_1"), x.get("cause_2")) if c and c != "none"}
    main = [h["cause_1"] == p["cause_1"] for h, p in rows]
    return {"items": len(rows), "main_cause": sum(main),
            "main_and_direction": sum(m and (h.get("direction") or "n/a") == (p.get("direction") or "n/a") for m, (h, p) in zip(main, rows)),
            "either_cause": sum(bool(causes(h) & causes(p)) for h, p in rows)}


# ---------------------------------------------------------------- command line

def find_items(state, ids: set[str]) -> dict[str, dict]:
    from label_app import is_blind, label_sheets
    out = {}
    for p in label_sheets(state.root):
        if is_blind(p):
            continue
        rel = p.relative_to(state.root).as_posix()
        try:
            sheet = state.sheet(rel)
        except Exception:  # noqa: BLE001
            continue
        for i, item_id in enumerate(sheet.df["item_id"].astype(str)):
            if item_id in ids and item_id not in out:
                out[item_id] = state.item(rel, i, MEASURE_M)
    return out


def main() -> None:
    from label_app import State
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("what", choices=["prompt", "inputs", "score"])
    ap.add_argument("file", type=Path, nargs="?")
    ap.add_argument("--root", type=Path, default=APP.parent)
    a = ap.parse_args()
    if a.what != "prompt" and a.file is None:
        ap.error(f"{a.what} needs a file")
    root = a.root.resolve()
    state, out = State(root), root / "pilot" / "ai_coach"
    out.mkdir(parents=True, exist_ok=True)
    if a.what == "prompt":
        (out / "prompt.md").write_text(build_prompt(state), encoding="utf-8")
        print(f"Wrote {out / 'prompt.md'}")
    elif a.what == "inputs":
        found = find_items(state, set(json.loads(a.file.read_text(encoding="utf-8"))))
        with open(out / "inputs.jsonl", "w", encoding="utf-8") as f:
            for item_id, d in found.items():
                f.write(json.dumps({"item_id": item_id, "input": facts(d)}) + "\n")
        print(f"Wrote {len(found)} runs to {out / 'inputs.jsonl'}")
    else:
        answers = {r["item_id"]: r for r in map(json.loads, a.file.read_text(encoding="utf-8").splitlines())}
        found = find_items(state, set(answers))
        rows = [(d["labels"], answers[k]) for k, d in found.items() if d["labels"].get("cause_1")]
        s = score(rows)
        lo, hi = wilson(s["main_cause"], s["items"])
        print(f"Main cause {s['main_cause']}/{s['items']} (95% range {lo:.0%}-{hi:.0%}); with direction {s['main_and_direction']}; "
              f"either cause {s['either_cause']}")
        for h, p in rows:
            if h["cause_1"] != p["cause_1"]:
                print(f"  {p['item_id']}: you {h['cause_1']}, coach {p['cause_1']}")


if __name__ == "__main__":
    main()
