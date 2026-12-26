"""Append today's B2 reading to its backlog line and to research/log.md.

The note is built from results/2026-12-26_b2_inputs.json, which
scripts/b2_inputs.py wrote. This script writes no number of its own and
decides nothing.
"""

import json
import os
from datetime import datetime, timezone

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BACKLOG = os.path.join(ROOT, "research", "backlog.md")
LOG = os.path.join(ROOT, "research", "log.md")
TODAY = datetime.now(timezone.utc).strftime("%Y-%m-%d")
RESULT = os.path.join(ROOT, "results", f"{TODAY}_b2_inputs.json")


def note(payload):
    named = ", ".join(f"{row['path']} {row['age_days']} days" for row in payload["files"])
    return (f" Rechecked {TODAY}: results/{TODAY}_b2_inputs.json shows {named}. "
            f"Both are past the {payload['limit_days']}-day freshness limit, and no "
            f"registered daemon refreshes them. A book built from them would be stale, "
            f"and a research run does not pull. Blocked on the Coinalyze inputs. "
            f"Unblocks when those two files are current.")


def main():
    payload = json.load(open(RESULT))
    if payload["provenance"]["written_at"][:10] != TODAY:
        raise SystemExit(f"results file is not from {TODAY}")
    text = open(BACKLOG).read()
    start = text.index("- B2. ")
    end = text.index("\n- ", start + 1)
    if f"Rechecked {TODAY}:" in text[start:end]:
        raise SystemExit("B2 note already present")
    open(BACKLOG, "w").write(text[:end] + note(payload) + text[end:])
    log_line = (f"{TODAY} B2: results/{TODAY}_b2_inputs.json stale "
                f"{payload['stale']} of {len(payload['files'])}.\n")
    log = open(LOG).read()
    if log_line in log:
        raise SystemExit("log line already present")
    open(LOG, "a").write(log_line)
    print("appended", TODAY, "stale", payload["stale"])


if __name__ == "__main__":
    main()
