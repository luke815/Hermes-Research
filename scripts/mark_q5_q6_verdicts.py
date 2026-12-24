"""Record the rejected verdict in the form the audit reads, on Q5 and Q6.

Each line already says "Verdict rejected 2026-11-21." The audit and the
picker read a verdict only when the word is capitalised, so both lines stay
open. The results files verify, and nothing else on the line changes.
"""

import os

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PATH = os.path.join(ROOT, "research", "backlog.md")
OLD = "Verdict rejected 2026-11-21."
NEW = "Rejected 2026-11-21."
ITEMS = ("Q5", "Q6")


def main():
    text = open(PATH).read()
    for item in ITEMS:
        start = text.index(f"- {item}. ")
        end = text.index("\n- ", start + 1)
        line = text[start:end]
        if line.count(OLD) != 1:
            raise SystemExit(f"{item}: found {line.count(OLD)} of the old verdict")
        text = text[:start] + line.replace(OLD, NEW, 1) + text[end:]
    open(PATH, "w").write(text)
    print("marked", len(ITEMS))


if __name__ == "__main__":
    main()
