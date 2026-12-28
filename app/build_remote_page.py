"""Build the private remote labeling page from label.bat's own screen.

    python app/build_remote_page.py --out remote_label_page.html

The page is label_app.html with its server calls swapped for remote_page_shim.js, so both
screens stay the same. Rebuild and republish it after any change to the labeling screen.
"""
from __future__ import annotations

import argparse
import json
import re
from pathlib import Path

from export_remote import config

APP = Path(__file__).resolve().parent


def build() -> str:
    page = (APP / "label_app.html").read_text(encoding="utf-8")
    shim = (APP / "remote_page_shim.js").read_text(encoding="utf-8")
    cfg = json.dumps(config()).replace("<", "\\u003c")
    marker = "const CFG = /*CONFIG*/{};"
    assert marker in page, "label_app.html changed: CONFIG marker missing"
    page = page.replace(marker, f"const CFG = {cfg};")
    api = re.search(r"async function api\(path, body\) \{.*?\n\}\n", page, re.S)
    assert api, "label_app.html changed: api() not found"
    page = page[:api.start()] + shim + page[api.end():]
    page = page.replace("</style>", "  #replayBtn { display:none; }   /* replays stay at home */\n</style>", 1)
    page = page.replace("<title>aaira labeling</title>",
                        '<title>aaira remote labeling</title>\n<meta name="claude:search" content="A private screen for labeling '
                        'sim racing corner runs from any computer or tablet. Pick a label sheet, compare a run against the '
                        'reference lap on traces and a line map, choose why time was lost, and save. The driver profile also fits a phone.">\n'
                        '<meta name="viewport" content="width=device-width, initial-scale=1">', 1)
    page = page.replace("Labels save into the sheet as you go.",
                        "Labels save privately as you go and reach your sheets at home at the next sync.")
    return page


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--out", type=Path, required=True)
    a = ap.parse_args()
    a.out.write_text(build(), encoding="utf-8")
    print(f"Wrote {a.out}")


if __name__ == "__main__":
    main()
