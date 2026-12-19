"""Append today's B1 reading: the book inputs are past the freshness limit."""

import json
import os
from datetime import datetime, timezone

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PATH = os.path.join(ROOT, "research", "backlog.md")
RESULT = os.path.join(ROOT, "results", "2026-12-19_b1_inputs.json")
ANCHOR = "- B1. "


def note(payload, today):
    named = ", ".join(f"{r['path']} {r['age_days']} days" for r in payload["files"][:3])
    return (f" Rechecked {today}: results/{today}_b1_inputs.json shows {named}. "
            f"All {payload['stale']} of {len(payload['files'])} are past the "
            f"{payload['limit_days']}-day freshness limit, and no registered daemon "
            f"refreshes them. A book built from them would be stale, and a research run "
            f"does not pull. Blocked on the Coinalyze inputs. Unblocks when those files "
            f"are current.")


def main():
    payload = json.load(open(RESULT))
    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    text = open(PATH).read()
    start = text.index(ANCHOR)
    end = text.index("\n- ", start + 1)
    if f"Rechecked {today}:" in text[start:end]:
        raise SystemExit("note already present")
    open(PATH, "w").write(text[:end] + note(payload, today) + text[end:])
    print("backlog updated", os.path.getsize(PATH))


if __name__ == "__main__":
    main()
