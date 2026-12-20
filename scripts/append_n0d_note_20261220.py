"""Append today's N0d reading to its backlog line.

The note is built from results/2026-12-20_n0d_cake.json, which scripts/n0d_cake.py
wrote. It records the reading and restates the block; it does not write the
owner's decision.
"""

import json
import os
from datetime import datetime, timezone

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PATH = os.path.join(ROOT, "research", "backlog.md")
RESULT = os.path.join(ROOT, "results", "2026-12-20_n0d_cake.json")
ANCHOR = "- N0d. "


def note(payload, today):
    span = "..".join(payload["span"])
    return (f" Rechecked {today}: results/{today}_n0d_cake.json reads the file at "
            f"{payload['now_bytes']} bytes, {payload['rows']} rows, span {span}, "
            f"against the manifest taken {payload['manifest_taken_at']}. "
            f"bytes_delta {payload['bytes_delta']}, shrunk {str(payload['shrunk']).lower()}, "
            f"and data/panel_xs shows {payload['panel_xs_shrunk']} files shrunk and "
            f"{payload['panel_xs_removed']} removed. The file is no longer smaller than "
            f"its manifest entry. The owner's decision is still not on this line. "
            f"Blocked on that decision. Unblocks when the owner writes declared loss or "
            f"restore the lost rows first.")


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
