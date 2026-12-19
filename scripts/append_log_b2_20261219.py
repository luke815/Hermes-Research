"""One line in research/log.md for the B2 reading. The number comes from the results file."""

import os

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
LOG = os.path.join(ROOT, "research", "log.md")
LINE = ("## 2026-12-19, B2 book inputs still stale\n\n"
        "B2: results/2026-12-19_b2_inputs.json shows data/raw/top100_daily.json and "
        "data/book_universe.json both 44 days old, past the 2-day limit. No registered "
        "daemon refreshes them.\n\n")


def main():
    text = open(LOG).read()
    if text.startswith("## 2026-12-19, B2 book inputs still stale"):
        raise SystemExit("line already present")
    open(LOG, "w").write(LINE + text)
    print("log", os.path.getsize(LOG))


if __name__ == "__main__":
    main()
