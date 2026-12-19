"""Put the date after the verdict word on the sweep-build lines.

S2 to S8 say \"Verdict 2026-11-NN: recorded, not admitted.\" The audit reads a
verdict only when the date follows the word. The results files those lines
name exist, and the words already on the line are not changed.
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
        old = f"Verdict {day}: recorded, not admitted."
        new = f"Verdict recorded {day}, not admitted."
        start = text.index(f"- {item}. ")
        end = text.index("\n- ", start + 1)
        line = text[start:end]
        if line.count(old) != 1:
            raise SystemExit(f"{item}: found {line.count(old)} of the old verdict")
        text = text[:start] + line.replace(old, new, 1) + text[end:]
    open(PATH, "w").write(text)
    print("moved", len(ITEMS))


if __name__ == "__main__":
    main()
