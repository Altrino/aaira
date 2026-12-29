"""One driver's profile as a single HTML file anyone can open: no server, no app, only the profile's numbers inside.
From the aaira folder:  .venv\\Scripts\\python app\\share_profile.py raw\\garage61_friends\\<friend> "Their Name" """
import json, re, sys
from datetime import date, timedelta
from pathlib import Path

APP = next(p for p in Path(__file__).resolve().parents if (p / "app" / "label_app.py").exists()) / "app"      # also works from raw\\garage61_friends
sys.path.insert(0, str(APP))
import label_app as L


def views(root: Path) -> dict:
    st = L.State(root.resolve())
    everything = st.profile()
    if not everything["points"]:
        raise SystemExit(f"No profile yet: {everything['skipped']}")
    out = {"all": everything}
    today = date.fromisoformat(everything["days"][-1]["day"])          # "last 30 days" = up to the last day driven
    out["last30"] = st.profile((today - timedelta(days=29)).isoformat(), today.isoformat())
    for month in sorted({d["day"][:7] for d in everything["days"]}):
        first = date.fromisoformat(month + "-01")
        last = (first + timedelta(days=31)).replace(day=1) - timedelta(days=1)
        out[f"{first}:{last}"] = st.profile(first.isoformat(), last.isoformat())
    return {"today": today.isoformat(), "views": out}


def page(data: dict, name: str) -> str:
    html = (APP / "label_app.html").read_text(encoding="utf-8")
    js = lambda x: json.dumps(x, default=L._clean, separators=(",", ":")).replace("<", "\\u003c")
    def swap(old, new):
        nonlocal html
        assert html.count(old) == 1, f"label_app.html changed: {old!r}"
        html = html.replace(old, new)
    swap("const CFG = /*CONFIG*/{};", f"const CFG = {js({'labels': {}, 'directions': [], 'dir_by_cause': {}, 'label_cols': [], 'golden_targets': [], 'invalid_reasons': []})};")
    api = re.search(r"async function api\(path, body\) \{.*?\n\}\n", html, re.S)
    html = html[:api.start()] + f"""const REMOTE = {{ix: {{today: {js(data['today'])}}}, views: {js(data['views'])}}};      // the numbers, ready-made
async function api(path) {{
  const view = new URL(path, "https://x/").searchParams.get("view");
  if (!REMOTE.views[view]) throw new Error("These dates aren't in this shared page.");
  return JSON.parse(JSON.stringify(REMOTE.views[view]));
}}
""" + html[api.end():]
    swap("<small>Driver profile · ${snapName(PROF.view)}</small>", f"<small>{name} · Driver profile · ${{snapName(PROF.view)}}</small>")
    swap("<ul><li>Plain code on your laps, no AI and no labels in any score.", "<ul><li>Laps from Garage 61: the 3 fastest plus random ones from each driving day used, 15 at most, so the page shows usual driving and not only the best laps. On long days the fastest still count a little extra.</li><li>Plain code on your laps, no AI in any score.")
    swap("</style>", "  header { display:none !important; }\n</style>")
    swap("<title>aaira labeling</title>", f'<title>{name}: driver profile</title>\n<meta name="viewport" content="width=device-width, initial-scale=1">')
    start = html.index("// start: reopen where you were")
    html = html[:start] + 'PROF.view = "all"; PROF.vs = "none"; PROF.top = 0;\ngoProfile();\n</script>\n</body>\n</html>\n'
    return re.sub(r"\s*\(Albert[^)]*\)", "", html)


def main():
    root, name = Path(sys.argv[1]), sys.argv[2]
    data = views(root)
    (root / "profile_views.json").write_text(json.dumps(data, default=L._clean), encoding="utf-8")
    out = root / f"{name.lower().replace(' ', '_')}_driver_profile.html"
    out.write_text(page(data, name), encoding="utf-8")
    P = data["views"]["all"]
    print(json.dumps({"file": str(out), "kb": out.stat().st_size // 1024, "facts": P["facts"], "skipped": P["skipped"], "views": list(data["views"]),
                      "ethos": {k: {x: v.get(x) for x in ("grade", "sure", "range", "corners", "runs", "missed_pct") if x in v} for k, v in P["ethos"][0]["all"].items() if isinstance(v, dict)}}, default=L._clean, indent=1))


if __name__ == "__main__":
    main()
