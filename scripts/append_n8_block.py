"""Append the N8 block note, citing the filled-week count the counter wrote."""

import json
import os

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BACKLOG = os.path.join(ROOT, "research", "backlog.md")
RESULT = os.path.join(ROOT, "results", "2026-12-19_n8_ledger_weeks.json")

ANCHOR = "Done when the card shows the live record beside the history."


def note(payload):
    filled = ", ".join(payload["weeks_filled"]) or "none"
    open_weeks = ", ".join(payload["weeks_open"]) or "none"
    return (f" Blocked 2026-12-19: results/2026-12-19_n8_ledger_weeks.json counts "
            f"{payload['filled_n']} filled week of {payload['need']} ({filled}); "
            f"open {open_weeks}. The summary waits for four filled weeks, and a "
            f"research run does not fill a week whose hold has not ended. "
            f"Unblocks when that file's filled_n is {payload['need']}.")


def main():
    payload = json.load(open(RESULT))
    text = open(BACKLOG).read()
    if text.count(ANCHOR) != 1:
        raise SystemExit(f"anchor count {text.count(ANCHOR)}")
    if "Blocked 2026-12-19" in text.split("- N9.")[0].split("- N8.")[1]:
        raise SystemExit("block note already present")
    open(BACKLOG, "w").write(text.replace(ANCHOR, ANCHOR + note(payload), 1))
    print("backlog updated", os.path.getsize(BACKLOG))


if __name__ == "__main__":
    main()
