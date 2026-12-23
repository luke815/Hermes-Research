"""Record the age of the files B4 is blocked on.

The clause needs the daily bars and the universe current, and it runs through
regime_tester/strategy.py. This reads the file dates and whether that module
is present. It does not pull and it does not run the backtest.
"""

import os
import sys
from datetime import datetime, timezone

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
from regime_tester.results_io import write_result  # noqa: E402

FILES = ("data/raw/top100_daily.json", "data/book_universe.json")
STRATEGY = "regime_tester/strategy.py"
LIMIT_DAYS = 2


def ages(today, root=ROOT):
    rows = []
    for rel in FILES:
        path = os.path.join(root, rel)
        if not os.path.exists(path):
            rows.append({"path": rel, "exists": False, "mtime": None, "age_days": None})
            continue
        when = datetime.fromtimestamp(os.path.getmtime(path), timezone.utc)
        day = when.strftime("%Y-%m-%d")
        rows.append({"path": rel, "exists": True, "mtime": when.strftime("%Y-%m-%dT%H:%M:%SZ"),
                     "age_days": (datetime.strptime(today, "%Y-%m-%d")
                                  - datetime.strptime(day, "%Y-%m-%d")).days})
    return rows


def main():
    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    rows = ages(today)
    stale = [r for r in rows if r["age_days"] is None or r["age_days"] > LIMIT_DAYS]
    payload = {"item": "B4", "today": today, "limit_days": LIMIT_DAYS,
               "files": rows, "stale": len(stale), "current": len(stale) == 0,
               "strategy_present": os.path.exists(os.path.join(ROOT, STRATEGY))}
    path = write_result("b4_inputs", payload, inputs=list(FILES) + [STRATEGY])
    print(f"stale {len(stale)} of {len(rows)} strategy {payload['strategy_present']}")
    print(path)


if __name__ == "__main__":
    main()
