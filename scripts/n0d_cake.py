"""Read the data_guard manifest entry for binance_CAKEUSDT.csv against the file now.

N0d's block is the owner's decision, which this script does not make and does not
ask for. It only records what the manifest and the file say today, so the backlog
note cites a results file instead of a typed count.
"""

import csv
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import data_guard  # noqa: E402

from regime_tester.results_io import write_result  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
NAME = "binance_CAKEUSDT.csv"
REL = "data/panel_xs"
MANIFEST = "ops/manifests/data__panel_xs.json"


def read():
    manifest = data_guard._load_manifest(REL, data_guard.MANIFESTS)
    entries = manifest["entries"] if manifest else {}
    entry = entries.get(NAME)
    path = os.path.join(ROOT, REL, NAME)
    stat = os.stat(path)
    with open(path, newline="") as handle:
        rows = list(csv.DictReader(handle))
    dates = [r["date"] for r in rows if r.get("date")]
    now = data_guard.scan(os.path.join(ROOT, REL))
    diff = data_guard.compare(entries, now) if entries else None
    return {
        "file": f"{REL}/{NAME}",
        "manifest": MANIFEST,
        "manifest_taken_at": manifest.get("taken_at") if manifest else None,
        "manifest_entry": entry,
        "now_bytes": stat.st_size,
        "now_sha256": data_guard._sha256(path),
        "rows": len(rows),
        "span": [dates[0], dates[-1]] if dates else [],
        "bytes_delta": None if entry is None else stat.st_size - entry["bytes"],
        "shrunk": NAME in diff["shrunk"] if diff else None,
        "rewritten": NAME in diff["rewritten"] if diff else None,
        "panel_xs_removed": len(diff["removed"]) if diff else None,
        "panel_xs_shrunk": len(diff["shrunk"]) if diff else None,
        "owner_decision_on_line": False,
    }


def main():
    payload = read()
    out = write_result("n0d_cake", payload, inputs=[f"{REL}/{NAME}", MANIFEST])
    print(out)


if __name__ == "__main__":
    main()
