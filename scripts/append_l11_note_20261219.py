"""Append today's L11 coverage reading to its backlog line."""

import json
import os

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BACKLOG = os.path.join(ROOT, "research", "backlog.md")
RESULT = os.path.join(ROOT, "results", "2026-12-19_l11_coverage.json")
ANCHOR = "- L11. "
MARKER = "Rechecked 2026-12-19:"


def note(payload):
    return (f" Rechecked 2026-12-19: results/2026-12-19_l11_coverage.json counts "
            f"{payload['dead_names']} dead names, {payload['panel_files']} panel files, "
            f"{payload['missing_file']} missing, and {payload['all_three_from_2021']} names "
            f"with funding, open interest and basis from 2021, earliest "
            f"{payload['earliest_first_bar']}. The vendor serves nothing earlier. "
            f"Blocked on the vendor's start date.")


def main():
    payload = json.load(open(RESULT))
    text = open(BACKLOG).read()
    start = text.index(ANCHOR)
    end = text.index("\n- ", start + 1)
    line = text[start:end]
    if MARKER in line:
        raise SystemExit("note already present")
    open(BACKLOG, "w").write(text[:end] + note(payload) + text[end:])
    print("backlog updated", os.path.getsize(BACKLOG))


if __name__ == "__main__":
    main()
