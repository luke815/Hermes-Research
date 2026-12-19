"""Append today's B2 reading: the two book inputs are past the freshness limit."""

import json
import os
from datetime import datetime, timezone

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PATH = os.path.join(ROOT, "research", "backlog.md")
RESULT = os.path.join(ROOT, "results", "2026-12-19_b2_inputs.json")
ANCHOR = "- B2. "


def note(payload, today):
    named = ", ".join(f"{r['path']} {r['age_days']} days" for r in payload["files"])
    return (f" Rechecked {today}: results/{today}_b2_inputs.json shows {named}. "
            f"Both are past the {payload['limit_days']}-day freshness limit, and no "
            f"registered daemon refreshes them. A book built from them would be stale, "
            f"and a research run does not pull. Blocked on the Coinalyze inputs. "
            f"Unblocks when those two files are current.")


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
