"""Record today's D3 reading: the hourly file the clause names, and nothing else."""

import os
from datetime import datetime, timezone

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PATH = os.path.join(ROOT, "research", "backlog.md")
HOURLY = os.path.join(ROOT, "research", "outside", "data", "hourly.pkl")
LAE = os.path.join(ROOT, "research", "outside", "data", "laevitas")
ANCHOR = "- D3. "


def reading():
    csvs = 0
    if os.path.isdir(LAE):
        csvs = len([n for n in os.listdir(LAE) if n.endswith("_1h.csv")])
    return {"pkl": os.path.exists(HOURLY), "dir": os.path.isdir(LAE), "hourly_csvs": csvs}


def main():
    found = reading()
    if found["pkl"]:
        raise SystemExit("hourly.pkl exists; this note is the blocked reading")
    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    text = open(PATH).read()
    start = text.index(ANCHOR)
    end = text.index("\n- ", start + 1)
    marker = f"Rechecked {today}:"
    if marker in text[start:end]:
        raise SystemExit("note already present")
    where = "absent" if not found["dir"] else f"holds {found['hourly_csvs']} hourly CSVs"
    note = (f" Rechecked {today}: research/outside/data/hourly.pkl is absent and "
            f"research/outside/data/laevitas is {where}, so there is nothing to mask and "
            f"nothing to backfill from. No registered daemon pulls the Laevitas hourly "
            f"store, and a research run does not pull. Blocked on the hourly files. "
            f"Unblocks when hourly.pkl exists or the harness masks the window and says so.")
    open(PATH, "w").write(text[:end] + note + text[end:])
    print(f"appended pkl={found['pkl']} dir={found['dir']} csvs={found['hourly_csvs']}")


if __name__ == "__main__":
    main()
