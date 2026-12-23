"""Append today's B5 reading to its backlog line and to research/log.md.

The note is built from results/2026-12-23_b5_inputs.json, which
scripts/b5_inputs.py wrote. This script writes no number of its own and
decides nothing.
"""

import json
import os
from datetime import datetime, timezone

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BACKLOG = os.path.join(ROOT, "research", "backlog.md")
LOG = os.path.join(ROOT, "research", "log.md")
TODAY = datetime.now(timezone.utc).strftime("%Y-%m-%d")
RESULT = os.path.join(ROOT, "results", f"{TODAY}_b5_inputs.json")


def note(payload):
    legs = "exists" if payload["book_legs"] else "does not exist"
    return (f" Rechecked {TODAY}: results/{TODAY}_b5_inputs.json shows the hourly store "
            f"newest bar {payload['hourly_last_bar']} ({payload['hourly_age_days']} days "
            f"behind), {payload['hourly_stale_files']} of {payload['hourly_files']} files "
            f"past the {payload['limit_days']}-day freshness limit and "
            f"{payload['hourly_current_files']} current. signals/book.csv has "
            f"{payload['book_rows']} rows and the book-legs file {legs}, so there is no "
            f"leg list to time. No registered daemon refreshes the hourly store. A timing "
            f"rule built from stale bars would not be a result, and a research run does "
            f"not pull. Blocked on the hourly store. Unblocks when the hourly files are "
            f"current.")


def main():
    payload = json.load(open(RESULT))
    if payload["provenance"]["written_at"][:10] != TODAY:
        raise SystemExit(f"results file is not from {TODAY}")
    text = open(BACKLOG).read()
    start = text.index("- B5. ")
    end = text.index("\n- R1. ", start + 1)
    if f"Rechecked {TODAY}:" in text[start:end]:
        raise SystemExit("B5 note already present")
    open(BACKLOG, "w").write(text[:end] + note(payload) + text[end:])
    log_line = (f"{TODAY} B5: results/{TODAY}_b5_inputs.json hourly last bar "
                f"{payload['hourly_last_bar']}, stale {payload['hourly_stale_files']} of "
                f"{payload['hourly_files']}, book rows {payload['book_rows']}.\n")
    log = open(LOG).read()
    if log_line in log:
        raise SystemExit("log line already present")
    open(LOG, "a").write(log_line)
    print("appended", TODAY, "stale", payload["hourly_stale_files"])


if __name__ == "__main__":
    main()
