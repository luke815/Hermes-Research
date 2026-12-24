"""Record the G21 to G24 verdicts in the form the audit reads.

Each line already says "Verdict 2026-11-22: rejected." or "Verdict 2026-11-22:
insufficient." The audit reads a verdict only when the date follows the word,
so the lines stay open. The results files verify, and nothing else changes.
"""

import os

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PATH = os.path.join(ROOT, "research", "backlog.md")
MOVES = {
    "G23": ("Verdict 2026-11-22: rejected.", "Rejected 2026-11-22."),
    "G24": ("Verdict 2026-11-22: rejected.", "Rejected 2026-11-22."),
    "G21": ("Verdict 2026-11-22: insufficient.", "Insufficient 2026-11-22."),
    "G22": ("Verdict 2026-11-22: rejected.", "Rejected 2026-11-22."),
}


def main():
    text = open(PATH).read()
    for item, (old, new) in MOVES.items():
        start = text.index(f"- {item}. ")
        end = text.index("\n", start)
        line = text[start:end]
        if line.count(old) != 1:
            raise SystemExit(f"{item}: found {line.count(old)} of the old verdict")
        text = text[:start] + line.replace(old, new, 1) + text[end:]
    open(PATH, "w").write(text)
    print("marked", len(MOVES))


if __name__ == "__main__":
    main()
