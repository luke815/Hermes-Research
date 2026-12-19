"""Count filled weeks in results/ls_ledger.csv for N8.

N8 asks for the ledger summary on the board after four filled weeks. A week is
filled when every row of that week that is not in alt_ls_board.LATE has a
rel_ret_7d. The count is written by write_result; this script changes nothing
else.
"""

import csv
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from alt_ls_board import LATE, LEDGER  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
from regime_tester.results_io import write_result  # noqa: E402

NEED = 4


def late(row):
    return (row["week"], row["side"], row["symbol"]) in LATE


def count_weeks(path):
    with open(path, newline="") as fh:
        rows = list(csv.DictReader(fh))
    weeks = sorted({r["week"] for r in rows})
    filled = []
    open_weeks = []
    for week in weeks:
        own = [r for r in rows if r["week"] == week and not late(r)]
        if own and all(r["rel_ret_7d"] for r in own):
            filled.append(week)
        else:
            open_weeks.append(week)
    return {"rows": len(rows), "weeks_listed": weeks, "weeks_filled": filled,
            "weeks_open": open_weeks, "late_rows": sum(1 for r in rows if late(r))}


def main():
    counted = count_weeks(LEDGER)
    filled_n = len(counted["weeks_filled"])
    payload = {**counted, "need": NEED, "filled_n": filled_n, "short_by": NEED - filled_n,
               "ready": filled_n >= NEED}
    path = write_result("n8_ledger_weeks", payload, inputs=["results/ls_ledger.csv"])
    print(f"weeks_filled {filled_n} of {NEED}: {', '.join(counted['weeks_filled']) or 'none'}")
    print(f"open: {', '.join(counted['weeks_open']) or 'none'}")
    print(path)


if __name__ == "__main__":
    main()
