"""Append today's L2 reading. The pull is the daemon's; this only records it."""

import json
import os

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BACKLOG = os.path.join(ROOT, "research", "backlog.md")
RESULT = os.path.join(ROOT, "results", "2026-12-19_l2_status.json")
ANCHOR = "- L2. "
MARKER = "Rechecked 2026-12-19:"


def note(payload):
    options, liquidations, puller = payload["options"], payload["liquidations"], payload["puller"]
    return (f" Rechecked 2026-12-19: results/2026-12-19_l2_status.json shows perpetual_closed "
            f"{payload['perpetual_closed']} and future_closed {payload['future_closed']}, "
            f"maturities walked {payload['maturities_walked']} of {payload['maturities_listed']}, "
            f"option files {options['files']} of {options['listed']} with {options['missing']} missing, "
            f"liquidation files {liquidations['files']} of {liquidations['listed']} with "
            f"{liquidations['missing']} missing. laevitas_pull pid {puller['pid']}, alive, phase "
            f"{puller['phase']}, cycles {puller['cycles']}, remaining {puller['remaining']}. "
            f"Blocked on the pull. Unblocks when that file shows option missing 0 and "
            f"liquidation missing 0.")


def main():
    payload = json.load(open(RESULT))
    text = open(BACKLOG).read()
    start = text.index(ANCHOR)
    end = text.index("\n- ", start + 1)
    if MARKER in text[start:end]:
        raise SystemExit("note already present")
    open(BACKLOG, "w").write(text[:end] + note(payload) + text[end:])
    print("backlog updated", os.path.getsize(BACKLOG))


if __name__ == "__main__":
    main()
