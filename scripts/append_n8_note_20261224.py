"""Append today's N8 reading to its backlog line and to research/log.md.

The note is built from results/2026-12-24_n8_ledger_weeks.json, which
scripts/n8_ledger_weeks.py wrote. This script writes no number of its own
and decides nothing. The previous block is replaced, not stacked.
"""

import json
import os
from datetime import datetime, timezone

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BACKLOG = os.path.join(ROOT, "research", "backlog.md")
LOG = os.path.join(ROOT, "research", "log.md")
TODAY = datetime.now(timezone.utc).strftime("%Y-%m-%d")
RESULT = os.path.join(ROOT, "results", f"{TODAY}_n8_ledger_weeks.json")

OLD = ("Blocked 2026-12-23: results/2026-12-23_n8_ledger_weeks.json counts "
       "2 filled week of 4 (2026-12-07, 2026-12-14); open 2026-12-21. The count "
       "moved from 1 because 2026-12-14 filled in the ledger. The summary waits "
       "for four filled weeks, and a research run does not fill a week whose "
       "hold has not ended. Unblocks when that file's filled_n is 4.")


def note(payload):
    filled = ", ".join(payload["weeks_filled"]) or "none"
    open_weeks = ", ".join(payload["weeks_open"]) or "none"
    return (f"Blocked {TODAY}: results/{TODAY}_n8_ledger_weeks.json counts "
            f"{payload['filled_n']} filled week of {payload['need']} ({filled}); "
            f"open {open_weeks}. The count is unchanged from the 2026-12-23 reading. "
            f"The summary waits for four filled weeks, and a research run does not "
            f"fill a week whose hold has not ended. Unblocks when that file's "
            f"filled_n is {payload['need']}.")


def main():
    payload = json.load(open(RESULT))
    if payload["provenance"]["written_at"][:10] != TODAY:
        raise SystemExit(f"results file is not from {TODAY}")
    text = open(BACKLOG).read()
    start = text.index("- N8. ")
    end = text.index("\n- ", start + 1)
    line = text[start:end]
    if f"Blocked {TODAY}:" in line:
        raise SystemExit("N8 note already present")
    if line.count(OLD) != 1:
        raise SystemExit("N8 anchor missing")
    text = text[:start] + line.replace(OLD, note(payload), 1) + text[end:]
    open(BACKLOG, "w").write(text)
    log_line = (f"{TODAY} N8: results/{TODAY}_n8_ledger_weeks.json filled_n "
                f"{payload['filled_n']} of {payload['need']}; unchanged from the "
                f"2026-12-23 reading.\n")
    log = open(LOG).read()
    if log_line in log:
        raise SystemExit("log line already present")
    open(LOG, "a").write(log_line)
    print("appended", TODAY, "filled_n", payload["filled_n"])


if __name__ == "__main__":
    main()
