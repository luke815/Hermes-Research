"""Record the state of the hourly store B5 is blocked on.

The clause needs current hourly bars and a leg list to time. This reads the
store, signals/book.csv and whether a book-legs file exists. It does not pull
and it does not time anything.
"""

import csv
import os
import sys
from datetime import datetime, timezone

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "scripts"))
sys.path.insert(0, ROOT)
import intraday_store  # noqa: E402
from regime_tester.results_io import write_result  # noqa: E402

LEDGER = os.path.join(ROOT, "signals", "book.csv")
LEGS = os.path.join(ROOT, "signals", "book_legs.json")
LIMIT_DAYS = 2


def day_of(epoch):
    return datetime.fromtimestamp(int(epoch), timezone.utc).strftime("%Y-%m-%d")


def reading(today):
    names = intraday_store.symbols()
    newest = None
    stale = 0
    today_dt = datetime.strptime(today, "%Y-%m-%d")
    for name in names:
        bars = intraday_store.read(name)
        if not bars:
            stale += 1
            continue
        last = day_of(bars[-1]["t"])
        newest = last if newest is None or last > newest else newest
        age = (today_dt - datetime.strptime(last, "%Y-%m-%d")).days
        if age > LIMIT_DAYS:
            stale += 1
    rows = 0
    if os.path.exists(LEDGER):
        with open(LEDGER, newline="") as handle:
            rows = sum(1 for _ in csv.DictReader(handle))
    return {
        "item": "B5",
        "today": today,
        "limit_days": LIMIT_DAYS,
        "hourly_files": len(names),
        "hourly_last_bar": newest,
        "hourly_age_days": None if newest is None else (
            today_dt - datetime.strptime(newest, "%Y-%m-%d")).days,
        "hourly_stale_files": stale,
        "hourly_current_files": len(names) - stale,
        "book_rows": rows,
        "book_legs": os.path.exists(LEGS),
    }


def main():
    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    payload = reading(today)
    path = write_result("b5_inputs", payload, inputs=["data/intraday", "signals/book.csv"])
    print(f"files {payload['hourly_files']} last {payload['hourly_last_bar']} "
          f"stale {payload['hourly_stale_files']} book_rows {payload['book_rows']} "
          f"legs {payload['book_legs']}")
    print(path)


if __name__ == "__main__":
    main()
