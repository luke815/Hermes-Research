"""Record the 2026-12-13 weekly round as blocked, and score nothing.

verify_panel.py on data/panel.csv failed on age before this script ran, and
a research run does not pull. The three queued cells (research/generated.md
items 39, 40, 41) are left unscored. This script reads the panel and the
signal ledger only to stamp what the check already showed, and it writes no
spread, no t-stat and no correlation.
"""

import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from regime_tester.results_io import write_result  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PANEL = "data/panel.csv"
LEDGER = "signals/ledger.csv"


def main():
    panel = os.path.join(ROOT, PANEL)
    with open(panel) as handle:
        rows = handle.read().splitlines()
    last = rows[-1].split(",")[0][:10] if len(rows) > 1 else ""
    ledger = os.path.join(ROOT, LEDGER)
    with open(ledger) as handle:
        ledger_lines = handle.read().splitlines()
    data_rows = max(0, len(ledger_lines) - 1)
    payload = {
        "job": "regime-weekly-research",
        "scored": False,
        "reason": "verify_panel.py FAIL age 4d > 2; a research run does not pull",
        "panel": PANEL,
        "panel_end": last,
        "panel_rows": len(rows) - 1,
        "candidates_tested": 0,
        "candidates_left_unscored": [
            "kst|raw|below|5|ret_10|pit_cross_section|none|daily",
            "pi_cycle|persistence|above|95|ret_10|pit_cross_section|none|daily",
            "trix|acceleration|above|95|ret_3|pit_cross_section|none|daily",
        ],
        "added": 0,
        "dropped": 0,
        "retested": 0,
        "ledger": LEDGER,
        "ledger_data_rows": data_rows,
        "live_hit_rate": None,
        "get_market_positioning_history": "not called",
    }
    path = write_result(
        "regime-weekly-research",
        payload,
        inputs=[PANEL, LEDGER],
    )
    print(json.dumps({"wrote": path, "panel_end": last, "ledger_data_rows": data_rows}))


if __name__ == "__main__":
    main()
