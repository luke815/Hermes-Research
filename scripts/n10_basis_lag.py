"""Record whether the hourly health line still lists basis_btc or basis_eth as lagged.

Reads results/<date>_hourly.json and the panel. Writes one results file and
nothing else. A column whose last row is blank is lagged; a column that is
present through the panel's last row is not.
"""

import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from regime_tester.results_io import write_result  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BASIS = ("basis_btc", "basis_eth")


def hourly_path(day, root=ROOT):
    return os.path.join(root, "results", f"{day}_hourly.json")


def read_hourly(day, root=ROOT):
    with open(hourly_path(day, root)) as handle:
        return json.load(handle)


def listed(source_lag):
    """basis stems the hourly line still names, in order."""
    lag = source_lag or {}
    return [name for name in BASIS if name in lag]


def panel_end(panel_path, root=ROOT):
    """The last date of the panel and the last date each basis column has a number."""
    import pandas as pd

    frame = pd.read_csv(os.path.join(root, panel_path))
    dates = frame.iloc[:, 0].astype(str)
    end = dates.iloc[-1][:10]
    last = {}
    for name in BASIS:
        values = pd.to_numeric(frame[name], errors="coerce")
        valid = values.last_valid_index()
        last[name] = None if valid is None else dates.iloc[valid][:10]
    return end, last


def payload_for(day, root=ROOT, panel_path="data/panel.csv"):
    hourly = read_hourly(day, root)
    end, last = panel_end(panel_path, root)
    lag = listed(hourly.get("source_lag"))
    return {
        "item": "N10",
        "day": day,
        "verify_panel": hourly.get("verify_panel"),
        "source_lag": hourly.get("source_lag") or {},
        "listed": lag,
        "panel_end": end,
        "basis_last": last,
        "clear": not lag and all(last[name] == end for name in BASIS),
    }


def main():
    from datetime import datetime, timezone

    day = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    payload = payload_for(day)
    path = write_result("n10_basis_lag", payload, inputs=["data/panel.csv", hourly_path(day)])
    print(path)
    print("listed", payload["listed"], "clear", payload["clear"])
    print("panel_end", payload["panel_end"], "basis_last", payload["basis_last"])
    return 0 if payload["clear"] else 2


if __name__ == "__main__":
    sys.exit(main())
