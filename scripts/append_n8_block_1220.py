"""Append today's N8 block note, citing the filled-week count the counter wrote."""

import json
import os

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BACKLOG = os.path.join(ROOT, "research", "backlog.md")
RESULT = os.path.join(ROOT, "results", "2026-12-20_n8_ledger_weeks.json")

OLD = ("Blocked 2026-12-19: results/2026-12-19_n8_ledger_weeks.json counts "
       "1 filled week of 4 (2026-12-07); open 2026-12-14. The summary waits for "
       "four filled weeks, and a research run does not fill a week whose hold "
       "has not ended. Unblocks when that file's filled_n is 4.")


def note(payload):
    filled = ", ".join(payload["weeks_filled"]) or "none"
    open_weeks = ", ".join(payload["weeks_open"]) or "none"
    return (f"Blocked 2026-12-20: results/2026-12-20_n8_ledger_weeks.json counts "
            f"{payload['filled_n']} filled week of {payload['need']} ({filled}); "
            f"open {open_weeks}. The summary waits for four filled weeks, and a "
            f"research run does not fill a week whose hold has not ended. "
            f"Unblocks when that file's filled_n is {payload['need']}.")


def main():
    payload = json.load(open(RESULT))
    text = open(BACKLOG).read()
    if text.count(OLD) != 1:
        raise SystemExit(f"anchor count {text.count(OLD)}")
    open(BACKLOG, "w").write(text.replace(OLD, note(payload), 1))
    print("backlog updated")


if __name__ == "__main__":
    main()
