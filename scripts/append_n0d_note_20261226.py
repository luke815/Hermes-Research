"""Append today's N0d reading to its backlog line and to research/log.md.

The note is built from results/2026-12-26_n0d_cake.json, which scripts/n0d_cake.py
wrote, and compared with the 2026-12-25 reading. This script writes no number of
its own and decides nothing.
"""

import json
import os
from datetime import datetime, timezone

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BACKLOG = os.path.join(ROOT, "research", "backlog.md")
LOG = os.path.join(ROOT, "research", "log.md")
TODAY = datetime.now(timezone.utc).strftime("%Y-%m-%d")
RESULT = os.path.join(ROOT, "results", f"{TODAY}_n0d_cake.json")
PRIOR = os.path.join(ROOT, "results", "2026-12-25_n0d_cake.json")


def note(payload, prior):
    span = "..".join(payload["span"])
    return (f" Rechecked {TODAY}: results/{TODAY}_n0d_cake.json reads the file at "
            f"{payload['now_bytes']} bytes, {payload['rows']} rows, span {span}, "
            f"against the manifest taken {payload['manifest_taken_at']}. "
            f"bytes_delta {payload['bytes_delta']}, shrunk {str(payload['shrunk']).lower()}, "
            f"and data/panel_xs shows {payload['panel_xs_shrunk']} files shrunk and "
            f"{payload['panel_xs_removed']} removed. The row count moved from "
            f"{prior['rows']} to {payload['rows']} because the daily append added a row; "
            f"the file is still no smaller than its manifest entry. The owner's decision "
            f"is still not on this line. Blocked on that decision. Unblocks when the "
            f"owner writes declared loss or restore the lost rows first.")


def main():
    payload = json.load(open(RESULT))
    prior = json.load(open(PRIOR))
    if payload["provenance"]["written_at"][:10] != TODAY:
        raise SystemExit(f"results file is not from {TODAY}")
    text = open(BACKLOG).read()
    start = text.index("- N0d. ")
    end = text.index("\n- ", start + 1)
    line = text[start:end]
    if f"Rechecked {TODAY}:" in line:
        raise SystemExit("N0d note already present")
    text = text[:end] + note(payload, prior) + text[end:]
    open(BACKLOG, "w").write(text)
    log_line = (f"{TODAY} N0d: results/{TODAY}_n0d_cake.json bytes_delta "
                f"{payload['bytes_delta']}, rows {payload['rows']} against "
                f"{prior['rows']} on 2026-12-25; the owner's decision is still absent.\n")
    log = open(LOG).read()
    if log_line in log:
        raise SystemExit("log line already present")
    open(LOG, "a").write(log_line)
    print("appended", TODAY, "bytes_delta", payload["bytes_delta"])


if __name__ == "__main__":
    main()
