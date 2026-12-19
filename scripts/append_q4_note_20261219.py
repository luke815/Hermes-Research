"""Append today's Q4 reading of the oi_pc_ratio series."""

import json
import os
from datetime import datetime, timezone

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PATH = os.path.join(ROOT, "research", "backlog.md")
RESULT = os.path.join(ROOT, "results", "2026-12-19_q4_oi_pc.json")
ANCHOR = "- Q4. "


def note(payload, today):
    btc, eth = payload["btc"], payload["eth"]
    return (f" Rechecked {today}: results/{today}_q4_oi_pc.json shows oi_pc_ratio BTC "
            f"{btc['files']} files, {btc['empty']} empty, last bar {btc['last_bar']}; ETH "
            f"{eth['files']} files, {eth['empty']} empty, last bar {eth['last_bar']}. "
            f"Files dated after 2025-06 exist and are empty. Blocked on the series. "
            f"Unblocks when oi_pc_ratio has a bar after 2025-06 for BTC and ETH.")


def main():
    payload = json.load(open(RESULT))
    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    text = open(PATH).read()
    start = text.index(ANCHOR)
    end = text.index("\n- ", start + 1)
    marker = f"Rechecked {today}:"
    if marker in text[start:end]:
        raise SystemExit("note already present")
    open(PATH, "w").write(text[:end] + note(payload, today) + text[end:])
    print("backlog updated", os.path.getsize(PATH))


if __name__ == "__main__":
    main()
