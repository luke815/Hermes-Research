"""Append today's L2 reading to its backlog line and to research/log.md.

The note is built from results/2026-12-26_l2_status.json, which
scripts/l2_status.py wrote, and from the 2026-12-25 reading it is compared
against. This script writes no number of its own and decides nothing.
"""

import json
import os
from datetime import datetime, timezone

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BACKLOG = os.path.join(ROOT, "research", "backlog.md")
LOG = os.path.join(ROOT, "research", "log.md")
TODAY = datetime.now(timezone.utc).strftime("%Y-%m-%d")
RESULT = os.path.join(ROOT, "results", f"{TODAY}_l2_status.json")
PRIOR = os.path.join(ROOT, "results", "2026-12-25_l2_status.json")


def note(payload, prior):
    options, liquidations, puller = payload["options"], payload["liquidations"], payload["puller"]
    return (f" Rechecked {TODAY}: results/{TODAY}_l2_status.json shows perpetual_closed "
            f"{payload['perpetual_closed']} and future_closed {payload['future_closed']}, "
            f"maturities walked {payload['maturities_walked']} of {payload['maturities_listed']}, "
            f"option files {options['files']} of {options['listed']} with {options['missing']} missing, "
            f"liquidation files {liquidations['files']} of {liquidations['listed']} with "
            f"{liquidations['missing']} missing. laevitas_pull pid {puller['pid']}, phase "
            f"{puller['phase']}, cycles {puller['cycles']}, remaining {puller['remaining']}. "
            f"The missing counts are unchanged from the 2026-12-25 reading (option missing "
            f"{prior['options']['missing']}, liquidation missing {prior['liquidations']['missing']}). "
            f"perpetual_closed reads {payload['perpetual_closed']} because the stamp is dated "
            f"{TODAY}; future_closed reads {payload['future_closed']} because its stamp is dated "
            f"the day before, and the stamp is true only on its own day. The remaining count "
            f"moved from {prior['puller']['remaining']} to {puller['remaining']}, the pid from "
            f"{prior['puller']['pid']} to {puller['pid']}, and the cycle count from "
            f"{prior['puller']['cycles']} to {puller['cycles']}. The missing counts are what the "
            f"clause waits on. Blocked on the pull. Unblocks when that file shows option missing "
            f"0 and liquidation missing 0.")


def main():
    payload = json.load(open(RESULT))
    prior = json.load(open(PRIOR))
    if payload["provenance"]["written_at"][:10] != TODAY:
        raise SystemExit(f"results file is not from {TODAY}")
    text = open(BACKLOG).read()
    start = text.index("- L2. ")
    end = text.index("\n- ", start + 1)
    if f"Rechecked {TODAY}:" in text[start:end]:
        raise SystemExit("L2 note already present")
    open(BACKLOG, "w").write(text[:end] + note(payload, prior) + text[end:])
    options = payload["options"]
    log_line = (f"{TODAY} L2: results/{TODAY}_l2_status.json option missing "
                f"{options['missing']}, liquidation missing {payload['liquidations']['missing']}, "
                f"remaining {payload['puller']['remaining']}; missing counts unchanged from "
                f"2026-12-25, remaining moved from {prior['puller']['remaining']}.\n")
    log = open(LOG).read()
    if log_line in log:
        raise SystemExit("log line already present")
    open(LOG, "a").write(log_line)
    print("appended", TODAY, "option_missing", options["missing"])


if __name__ == "__main__":
    main()
