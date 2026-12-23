"""The AI Coach's kit: what it reads (facts per corner run), its prompt, and its score.

    .venv\\Scripts\\python app\\ai_coach.py prompt                 the full prompt: ai_coach_prompt.md + your golden examples
    .venv\\Scripts\\python app\\ai_coach.py inputs <item_ids.json>  one block of facts per run, your labels left out
    .venv\\Scripts\\python app\\ai_coach.py score <answers.jsonl>   the coach's answers against your labels

Output goes to pilot\\ai_coach\\ (your data, never in the repo). No AI is called here: paste or send the
prompt and the inputs to the model, and save one JSON answer per line, each with its item_id.

Facts come from the same code as the labeling screen (label_app.State.item), plus two things the screen
does not measure: the release read at 60/40/20% brake, and the line gap at each stage of the corner.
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
TRACE_STEP_M = 20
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

    out = [f"Session: {info['session']}. Corner {info['corner']}, {a}-{b} m (its braking zone to the next).",
           f"Lost {info['corner_delta_s']} s to the reference (fastest run of this corner). Against your typical run: {info['corner_vs_median_s']} s."
           + (f" Off track: {info['offtrack_here']}." if info.get("offtrack_here") else ""),
           "Time lost by part: " + ", ".join(f"{p['name']} {a + p['from_m']}-{a + p['to_m']} m {p['s']:+.3f} s" for p in item["phases"]) + ".",
           *brake_lines(zones["run"], zones["ref"])]
    if not zones["run"] and not zones["ref"]:
        out.append(f"- Lift: {said('throttle_off_m', 'lift_m', 'min_throttle')}.")
    elif "throttle_off_m" in F:
        out.append(f"- Off throttle before braking: {said('throttle_off_m')}.")
    out += [f"- Speed: {said('entry_kmh', 'min_kmh', 'apex_m', 'exit_kmh')}.",
            f"- Throttle: {said('coast_m', 'throttle_on_m', 'full_throttle_m', 'throttle_lift')}.",
            line_facts(t, a, b, [("at the brakes", zones["ref"][0]["on"] if zones["ref"] else None), ("turn-in", ref_at("turn_in_m")),
                                 ("slowest point", ref_at("apex_m")), ("full throttle", ref_at("full_throttle_m"))]),
            f"- Turning: {said('turn_in_m', 'steer_peak_deg', 'yaw_peak_dps', 'steer_corrections')}."]
    for flag, name in (("abs", "ABS on"), ("grip", "wheelspin or slide on throttle (estimated)")):
        if t["run"].get(flag) and t["ref"].get(flag):
            n = [int(2 * np.nansum(col(w, flag)[inside])) for w in ("run", "ref")]
            if max(n) >= 6:
                out.append(f"- {name}: {n[0]} m vs {n[1]} m.")

    partial = d[inside & ((col("run", "throttle") < FULL_THROTTLE) | (col("ref", "throttle") < FULL_THROTTLE))]
    grid = np.arange(a, b + 1, 10)
    gap = np.interp(grid, d, t["gap"])
    grew = [(np.interp(min(m + GROW_M, b), grid, gap) - g, int(m)) for m, g in zip(grid, gap) if m + GROW_M <= b]
    if grew:
        g, m = max(grew)
        out.insert(3, f"Gap grew most at {m}-{m + GROW_M} m ({g:+.3f} s).")
    out.append("m | km/h you/ref | brake % | throttle % | steer deg | yaw deg/s | line m (+ = tighter) | time behind s")
    cols = {k: (col("run", k), col("ref", k)) for k in ("speed", "brake", "throttle", "steer", "yaw_rate")}
    start = max(a - TRACE_STEP_M, d[0])
    base = float(np.interp(a, d, t["gap"]))
    for m in np.arange(start, b + 1, TRACE_STEP_M):
        if m > a and not (partial.size and np.abs(partial - m).min() <= TRACE_NEAR_M):
            continue
        k = int(np.argmin(np.abs(d - m)))
        pair = lambda name, scale=1: "/".join(f"{x[k] * scale:.0f}" for x in cols[name])
        ln = t["line"][k] if t.get("line") else None
        out.append(f"{d[k]:.0f} | {pair('speed')} | {pair('brake', 100)} | {pair('throttle', 100)} | {pair('steer')} | {pair('yaw_rate')} | "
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
            d = state.item(g["sheet"], g["index"])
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
                out[item_id] = state.item(rel, i)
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
