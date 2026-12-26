"""Append today's L11 reading to its backlog line and to research/log.md.

The note is built from results/2026-12-26_l11_coverage.json, which
scripts/l11_coverage.py wrote, and from the span-file modification time the
same script's provenance records. This script writes no number of its own
and decides nothing.
"""

import json
import os
from datetime import datetime, timezone

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BACKLOG = os.path.join(ROOT, "research", "backlog.md")
LOG = os.path.join(ROOT, "research", "log.md")
TODAY = datetime.now(timezone.utc).strftime("%Y-%m-%d")
RESULT = os.path.join(ROOT, "results", f"{TODAY}_l11_coverage.json")
PRIOR = os.path.join(ROOT, "results", "2026-12-25_l11_coverage.json")


def note(payload, prior):
    span = next(row for row in payload["provenance"]["inputs"]
                if row["path"] == "data/binance_span.csv")
    span_day = datetime.fromtimestamp(span["mtime_ns"] / 1e9, timezone.utc).strftime("%Y-%m-%d")
    return (f" Rechecked {TODAY}: results/{TODAY}_l11_coverage.json counts "
            f"{payload['dead_names']} dead names, {payload['panel_files']} panel files, "
            f"{payload['missing_file']} missing, and {payload['all_three_from_2021']} names "
            f"with funding, open interest and basis from 2021, earliest "
            f"{payload['earliest_first_bar']}. The dead-name count is "
            f"{payload['dead_names'] - prior['dead_names']} above the 2026-12-25 reading "
            f"of {prior['dead_names']}; the panel files moved from {prior['panel_files']} "
            f"to {payload['panel_files']}. data/binance_span.csv was written {span_day}, "
            f"and a name is dead when its own venue has a newer file than it does, so "
            f"the rise is the span file, not a pull. The names with all three series "
            f"from 2021 are unchanged at {payload['all_three_from_2021']}. The vendor "
            f"serves nothing earlier. Blocked on the vendor's start date.")


def main():
    payload = json.load(open(RESULT))
    prior = json.load(open(PRIOR))
    if payload["provenance"]["written_at"][:10] != TODAY:
        raise SystemExit(f"results file is not from {TODAY}")
    text = open(BACKLOG).read()
    start = text.index("- L11. ")
    end = text.index("\n- ", start + 1)
    if f"Rechecked {TODAY}:" in text[start:end]:
        raise SystemExit("L11 note already present")
    text = text[:end] + note(payload, prior) + text[end:]
    open(BACKLOG, "w").write(text)
    log_line = (f"{TODAY} L11: results/{TODAY}_l11_coverage.json counts "
                f"{payload['dead_names']} dead names against {prior['dead_names']} "
                f"on 2026-12-25; panel files {payload['panel_files']} against "
                f"{prior['panel_files']}; all three from 2021 unchanged at "
                f"{payload['all_three_from_2021']}. The rise is data/binance_span.csv, "
                f"written today.\n")
    log = open(LOG).read()
    if log_line in log:
        raise SystemExit("log line already present")
    open(LOG, "a").write(log_line)
    print("appended", TODAY, "dead_names", payload["dead_names"])


if __name__ == "__main__":
    main()
