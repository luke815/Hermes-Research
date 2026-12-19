"""Record the age of the files B1 is blocked on.

The clause needs data/raw/top100_daily.json, data/book_universe.json and
data/betas.json current. This reads their modification dates and writes the
reading. It does not pull and it does not build the book.
"""

import os
from datetime import datetime, timezone

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys_path = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
import sys
sys.path.insert(0, sys_path)
from regime_tester.results_io import write_result  # noqa: E402

FILES = ("data/raw/top100_daily.json", "data/book_universe.json", "data/betas.json",
         "data/sectors.json", "data/universe_top150.json")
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
    payload = {"item": "B1", "today": today, "limit_days": LIMIT_DAYS,
               "files": rows, "stale": len(stale), "current": len(stale) == 0}
    path = write_result("b1_inputs", payload, inputs=list(FILES))
    print(f"stale {len(stale)} of {len(rows)}")
    print(path)


if __name__ == "__main__":
    main()
