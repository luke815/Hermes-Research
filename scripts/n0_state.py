"""Record what N0 found on this run: the macro pull's record path and the panel's missing days.

Numbers are read from the files, not typed.
"""

import json
import os
import sys
from datetime import datetime, timezone

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from regime_tester.results_io import write_result  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def main():
    today = datetime.now(timezone.utc).date()
    raw = os.path.join(ROOT, "data", "raw")
    ends = {}
    for name in ("coinalyze_ohlcv-history.json", "coinalyze_funding-rate-history.json",
                 "coinalyze_open-interest-history.json", "coinalyze_liquidation-history.json",
                 "coinalyze_long-short-ratio-history.json"):
        body = json.load(open(os.path.join(raw, name)))
        lasts = [s["history"][-1]["t"] for s in body["data"] if s.get("history")]
        ends[name] = datetime.fromtimestamp(max(lasts), timezone.utc).date().isoformat()
    panel_end = None
    panel = os.path.join(ROOT, "data", "panel.csv")
    with open(panel) as handle:
        for line in handle:
            day = line.split(",", 1)[0][:10]
            if day[:2] == "20":
                panel_end = day
    payload = {
        "item": "N0",
        "today": today.isoformat(),
        "panel_end": panel_end,
        "panel_age_days": (today - datetime.fromisoformat(panel_end).date()).days,
        "coinalyze_ends": ends,
        "macro_record_path": "data/macro",
        "note": "macro_pull recorded writes against 'macro_pull', a directory with no manifest, so record_write raised and the daily refresh reported macro failed. It now records against data/macro. The panel stops where the Coinalyze funding file stops; the refresh was stopped by a 429.",
    }
    path = write_result("n0_state", payload, inputs=["data/panel.csv", "data/raw/coinalyze_funding-rate-history.json"])
    print(path)


if __name__ == "__main__":
    main()
