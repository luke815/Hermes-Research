"""Append today's X1 reading to its backlog line and to research/log.md.

The note is built from results/2026-12-23_x1_sweep_retired.json, which
scripts/x1_sweep_retired.py wrote. This script writes no number of its own
and decides nothing.
"""

import json
import os
from datetime import datetime, timezone

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BACKLOG = os.path.join(ROOT, "research", "backlog.md")
LOG = os.path.join(ROOT, "research", "log.md")
TODAY = datetime.now(timezone.utc).strftime("%Y-%m-%d")
RESULT = os.path.join(ROOT, "results", f"{TODAY}_x1_sweep_retired.json")


def note(payload):
    return (f" Rechecked {TODAY}: results/{TODAY}_x1_sweep_retired.json shows "
            f"sweep_xs in_disabled {str(payload['in_disabled']).lower()} and in_alive "
            f"{str(payload['in_alive']).lower()}. N1 retired the sweep on 2026-11-26 and "
            f"N0f disabled it, so the cells-per-hour rate cannot be produced. "
            f"Blocked on the retirement. Unblocks when the owner re-enables sweep_xs.")


def main():
    payload = json.load(open(RESULT))
    if payload["provenance"]["written_at"][:10] != TODAY:
        raise SystemExit(f"results file is not from {TODAY}")
    text = open(BACKLOG).read()
    start = text.index("- X1. ")
    end = text.index("\n- ", start + 1)
    if f"Rechecked {TODAY}:" in text[start:end]:
        raise SystemExit("X1 note already present")
    open(BACKLOG, "w").write(text[:end] + note(payload) + text[end:])
    log_line = (f"{TODAY} X1: results/{TODAY}_x1_sweep_retired.json shows sweep_xs "
                f"in_disabled {str(payload['in_disabled']).lower()} and in_alive "
                f"{str(payload['in_alive']).lower()}.\n")
    log = open(LOG).read()
    if log_line in log:
        raise SystemExit("log line already present")
    open(LOG, "a").write(log_line)
    print("appended", TODAY, "blocked", payload["blocked_on_retirement"])


if __name__ == "__main__":
    main()
