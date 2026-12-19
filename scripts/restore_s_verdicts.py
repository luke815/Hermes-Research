"""Put the sweep-build verdicts back as they were.

\"recorded\" is not a closing word, so moving the date changed nothing the
audit reads and rewrote a historical line. This restores the original wording.
"""

import os

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PATH = os.path.join(ROOT, "research", "backlog.md")
ITEMS = {"S2": "2026-11-05", "S3": "2026-11-05", "S4": "2026-11-05",
         "S5": "2026-11-05", "S6": "2026-11-05", "S7": "2026-11-12",
         "S8": "2026-11-13"}


def main():
    text = open(PATH).read()
    for item, day in ITEMS.items():
        old = f"Verdict recorded {day}, not admitted."
        new = f"Verdict {day}: recorded, not admitted."
        start = text.index(f"- {item}. ")
        end = text.index("\n- ", start + 1)
        line = text[start:end]
        if line.count(old) != 1:
            raise SystemExit(f"{item}: found {line.count(old)} of the moved verdict")
        text = text[:start] + line.replace(old, new, 1) + text[end:]
    open(PATH, "w").write(text)
    print("restored", len(ITEMS))


if __name__ == "__main__":
    main()
