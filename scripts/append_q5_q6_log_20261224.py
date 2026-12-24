"""Record the Q5 and Q6 verdict marks in research/log.md.

The marks were written by scripts/mark_q5_q6_verdicts.py. This script writes
no number of its own.
"""

import os
from datetime import datetime, timezone

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
LOG = os.path.join(ROOT, "research", "log.md")
TODAY = datetime.now(timezone.utc).strftime("%Y-%m-%d")
LINE = (f"{TODAY} Q5 Q6: the rejected verdict of 2026-11-21 is now in the form "
        f"the audit reads (results/2026-11-21_q5_crowded_shorts.json, "
        f"results/2026-11-21_q6_xs_momentum.json).\n")


def main():
    log = open(LOG).read()
    if LINE in log:
        raise SystemExit("log line already present")
    open(LOG, "a").write(LINE)
    print("appended", TODAY)


if __name__ == "__main__":
    main()
