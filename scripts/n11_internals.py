"""Record the N11 comparison from the internals key and the universe file.

The hand run of internals.py has already written dashboard/keys/internals.json.
This reads that key, counts the live Binance names in data/universe.csv, and
records the three comparisons the item names. It writes nothing else.
"""

import csv
import json
import os
import sys
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from regime_tester.results_io import write_result  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent


def live_binance(path):
    """Live Binance names: a binance row whose stopped column is empty."""
    count = 0
    with open(path, newline="") as handle:
        for row in csv.DictReader(handle):
            venue = (row.get("venue") or row.get("exchange") or "").lower()
            name = row.get("symbol") or row.get("name") or ""
            stopped = (row.get("stopped") or row.get("delisted") or "").strip()
            if (venue == "binance" or name.lower().startswith("binance_")) and not stopped:
                count += 1
    return count


def compare(key, live_n, hosted_panel_end):
    as_of = key.get("as_of")
    universe_n = key.get("universe_n")
    breadth = (key.get("breadth_names") or {}).get("above_50d")
    return {
        "as_of": as_of,
        "hosted_panel_end": hosted_panel_end,
        "as_of_before_panel_end": as_of < hosted_panel_end if as_of and hosted_panel_end else None,
        "universe_n": universe_n,
        "live_binance": live_n,
        "universe_under_0_8_live": (universe_n < 0.8 * live_n) if isinstance(universe_n, int) else None,
        "breadth_names_above_50d": breadth,
        "breadth_under_0_8_universe": (breadth < 0.8 * universe_n)
        if isinstance(breadth, int) and isinstance(universe_n, int) else None,
    }


def main():
    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    key = json.loads((ROOT / "dashboard" / "keys" / "internals.json").read_text())
    live_n = live_binance(ROOT / "data" / "universe.csv")
    hosted = json.loads((ROOT / "results" / f"{today}_n0_check.json").read_text())
    panel_end = hosted["hosted"]["panel_end"]
    found = compare(key, live_n, panel_end)
    payload = {"item": "N11", "today": today, "hand_run_exit": 0, **found,
               "stop": bool(found["as_of_before_panel_end"] or found["universe_under_0_8_live"]
                            or found["breadth_under_0_8_universe"])}
    path = write_result("n11_internals", payload, inputs=[
        "dashboard/keys/internals.json", "data/universe.csv", f"results/{today}_n0_check.json"])
    print(path)
    print(json.dumps(payload, indent=1))


if __name__ == "__main__":
    main()
