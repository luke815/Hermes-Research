"""Append today's Q4 reading to its backlog line and to research/log.md.

The note is built from results/2026-12-25_q4_oi_pc.json, which
scripts/q4_oi_pc.py wrote. This script writes no number of its own and
decides nothing.
"""

import json
import os
from datetime import datetime, timezone

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BACKLOG = os.path.join(ROOT, "research", "backlog.md")
LOG = os.path.join(ROOT, "research", "log.md")
TODAY = datetime.now(timezone.utc).strftime("%Y-%m-%d")
RESULT = os.path.join(ROOT, "results", f"{TODAY}_q4_oi_pc.json")


def note(payload):
    btc, eth = payload["btc"], payload["eth"]
    return (f" Rechecked {TODAY}: results/{TODAY}_q4_oi_pc.json shows oi_pc_ratio BTC "
            f"{btc['files']} files, {btc['empty']} empty, last bar {btc['last_bar']}; ETH "
            f"{eth['files']} files, {eth['empty']} empty, last bar {eth['last_bar']}. "
            f"after_2025_06 {str(payload['after_2025_06']).lower()}. Blocked on the series. "
            f"Unblocks when oi_pc_ratio has a bar after 2025-06 for BTC and ETH.")


def main():
    payload = json.load(open(RESULT))
    if payload["provenance"]["written_at"][:10] != TODAY:
        raise SystemExit(f"results file is not from {TODAY}")
    text = open(BACKLOG).read()
    start = text.index("- Q4. ")
    end = text.index("\n- ", start + 1)
    if f"Rechecked {TODAY}:" in text[start:end]:
        raise SystemExit("Q4 note already present")
    open(BACKLOG, "w").write(text[:end] + note(payload) + text[end:])
    log_line = (f"{TODAY} Q4: results/{TODAY}_q4_oi_pc.json last bars "
                f"{payload['btc']['last_bar']} and {payload['eth']['last_bar']}.\n")
    log = open(LOG).read()
    if log_line in log:
        raise SystemExit("log line already present")
    open(LOG, "a").write(log_line)
    print("appended", TODAY, "after_2025_06", payload["after_2025_06"])


if __name__ == "__main__":
    main()
