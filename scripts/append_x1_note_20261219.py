"""Append today's X1 reading: the sweep is retired, so the rate clause cannot fire."""

import json
import os

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BACKLOG = os.path.join(ROOT, "research", "backlog.md")
RESULT = os.path.join(ROOT, "results", "2026-12-19_x1_sweep_retired.json")
ANCHOR = "- X1. "
MARKER = "Rechecked 2026-12-19:"


def note(payload):
    return (f" Rechecked 2026-12-19: results/2026-12-19_x1_sweep_retired.json shows "
            f"sweep_xs in_disabled {str(payload['in_disabled']).lower()} and in_alive "
            f"{str(payload['in_alive']).lower()}. N1 retired the sweep on 2026-11-26 and "
            f"N0f disabled it, so the cells-per-hour rate cannot be produced. "
            f"Blocked on the retirement. Unblocks when the owner re-enables sweep_xs.")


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
