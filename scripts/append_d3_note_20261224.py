"""Append today's D3 reading to its backlog line and to research/log.md.

The note is built from results/2026-12-24_d3_hourly.json, which
scripts/d3_hourly.py wrote. This script writes no number of its own and
decides nothing.
"""

import json
import os
from datetime import datetime, timezone

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BACKLOG = os.path.join(ROOT, "research", "backlog.md")
LOG = os.path.join(ROOT, "research", "log.md")
TODAY = datetime.now(timezone.utc).strftime("%Y-%m-%d")
RESULT = os.path.join(ROOT, "results", f"{TODAY}_d3_hourly.json")


def note(payload):
    if payload["hourly_pkl"] or payload["laevitas_dir"]:
        raise SystemExit("the blocked reading no longer holds")
    return (f" Rechecked {TODAY}: results/{TODAY}_d3_hourly.json shows hourly_pkl "
            f"{str(payload['hourly_pkl']).lower()} and laevitas_dir "
            f"{str(payload['laevitas_dir']).lower()} with {payload['hourly_csvs']} hourly "
            f"CSVs, so there is nothing to mask and nothing to backfill from. No "
            f"registered daemon pulls the Laevitas hourly store, and a research run does "
            f"not pull. Blocked on the hourly files. Unblocks when hourly.pkl exists or "
            f"the harness masks the window and says so.")


def main():
    payload = json.load(open(RESULT))
    if payload["provenance"]["written_at"][:10] != TODAY:
        raise SystemExit(f"results file is not from {TODAY}")
    text = open(BACKLOG).read()
    start = text.index("- D3. ")
    end = text.index("\n- ", start + 1)
    if f"Rechecked {TODAY}:" in text[start:end]:
        raise SystemExit("D3 note already present")
    open(BACKLOG, "w").write(text[:end] + note(payload) + text[end:])
    log_line = (f"{TODAY} D3: results/{TODAY}_d3_hourly.json shows hourly_pkl "
                f"{str(payload['hourly_pkl']).lower()} and laevitas_dir "
                f"{str(payload['laevitas_dir']).lower()}.\n")
    log = open(LOG).read()
    if log_line in log:
        raise SystemExit("log line already present")
    open(LOG, "a").write(log_line)
    print("appended", TODAY)


if __name__ == "__main__":
    main()
