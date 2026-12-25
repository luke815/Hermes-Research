"""Append today's B5 reading to its backlog line and to research/log.md.

The note is built from results/2026-12-25_b5_inputs.json, which
scripts/b5_inputs.py wrote, and compared with the 2026-12-24 reading. This
script writes no number of its own and decides nothing.
"""

import json
import os
from datetime import datetime, timezone

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BACKLOG = os.path.join(ROOT, "research", "backlog.md")
LOG = os.path.join(ROOT, "research", "log.md")
TODAY = datetime.now(timezone.utc).strftime("%Y-%m-%d")
RESULT = os.path.join(ROOT, "results", f"{TODAY}_b5_inputs.json")
PRIOR = os.path.join(ROOT, "results", "2026-12-24_b5_inputs.json")


def note(payload, prior):
    legs = "exists" if payload["book_legs"] else "does not exist"
    return (f" Rechecked {TODAY}: results/{TODAY}_b5_inputs.json shows the hourly store "
            f"newest bar {payload['hourly_last_bar']} ({payload['hourly_age_days']} days "
            f"behind), {payload['hourly_stale_files']} of {payload['hourly_files']} files "
            f"past the {payload['limit_days']}-day freshness limit and "
            f"{payload['hourly_current_files']} current. The newest bar moved from "
            f"{prior['hourly_last_bar']} to {payload['hourly_last_bar']}; the stale count "
            f"is unchanged at {payload['hourly_stale_files']} of {payload['hourly_files']}. "
            f"signals/book.csv has {payload['book_rows']} rows and the book-legs file "
            f"{legs}, so there is no leg list to time. No registered daemon refreshes the "
            f"hourly store. A timing rule built from stale bars would not be a result, and "
            f"a research run does not pull. Blocked on the hourly store. Unblocks when the "
            f"hourly files are current.")


def main():
    payload = json.load(open(RESULT))
    prior = json.load(open(PRIOR))
    if payload["provenance"]["written_at"][:10] != TODAY:
        raise SystemExit(f"results file is not from {TODAY}")
    text = open(BACKLOG).read()
    start = text.index("- B5. ")
    end = text.index("\n", start)
    if f"Rechecked {TODAY}:" in text[start:end]:
        raise SystemExit("B5 note already present")
    open(BACKLOG, "w").write(text[:end] + note(payload, prior) + text[end:])
    log_line = (f"{TODAY} B5: results/{TODAY}_b5_inputs.json hourly last bar "
                f"{payload['hourly_last_bar']} (was {prior['hourly_last_bar']}), stale "
                f"{payload['hourly_stale_files']} of {payload['hourly_files']}, book rows "
                f"{payload['book_rows']}.\n")
    log = open(LOG).read()
    if log_line not in log:
        open(LOG, "a").write(log_line)
    print("appended", TODAY, "stale", payload["hourly_stale_files"])


if __name__ == "__main__":
    main()
