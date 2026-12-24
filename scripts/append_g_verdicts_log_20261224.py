"""Record the G21 to G24 verdict marks in research/log.md.

The marks were written by scripts/mark_g21_g24_verdicts.py. This script
writes no number of its own.
"""

import os
from datetime import datetime, timezone

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
LOG = os.path.join(ROOT, "research", "log.md")
TODAY = datetime.now(timezone.utc).strftime("%Y-%m-%d")
LINE = (f"{TODAY} G21 G22 G23 G24: the verdicts of 2026-11-22 are now in the "
        f"form the audit reads (results/2026-11-22_g21_bb_pct.json, "
        f"results/2026-11-22_g22_bb_width.json, "
        f"results/2026-11-22_g23_td_setup.json, "
        f"results/2026-11-22_g24_roc_12.json).\n")


def main():
    log = open(LOG).read()
    if LINE in log:
        raise SystemExit("log line already present")
    open(LOG, "a").write(LINE)
    print("appended", TODAY)


if __name__ == "__main__":
    main()
