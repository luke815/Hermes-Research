"""Put the date after the verdict word on Q3, Q5 and Q6.

Each line already says \"Verdict 2026-11-21: rejected.\" The audit reads a
verdict only when the date follows the word, so the line stays open. The
results files verify, and the words already on the line are not changed.
"""

import os

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PATH = os.path.join(ROOT, "research", "backlog.md")
OLD = "Verdict 2026-11-21: rejected."
NEW = "Verdict rejected 2026-11-21."
ITEMS = ("Q3", "Q5", "Q6")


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
    print("moved", len(ITEMS))


if __name__ == "__main__":
    main()
