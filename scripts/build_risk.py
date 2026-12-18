"""Write the risk card, dashboard/keys/risk.json, and record it. The only writer of that key.

Reads data/panel.csv and the derivatives store (regime_tester.derivatives.market_measures) once, builds the readings
frame once, walks the state machine once, and writes the whole key from that walk through regime_tester.risk_card:
the state, dial and rules, the vol scalar the dial used, the inputs on the same row with each source's last date
and a stale flag, the analogs, the transitions, the paper track and the last 365 days of dial and state. The paper
track keeps the start date of the key already on disk, or, when that key has none, of the newest
results/<date>_risk_daily.json; it starts on the card's as_of only when neither has one.

A card whose parts disagree (risk_card.check_card: a part for another day, or a dial that is not the state's dial
at the vol scalar shown) is not written: one line starting RISK-CARD-REFUSED, exit 3, nothing written. Otherwise
the key is written, and results/<date>_risk_daily.json carries the same card, written by this script through
write_result.

scripts/recover.py runs it in the daily refresh after ls_board and before assemble, so the morning push carries the
card for the panel's last day. The scheduler's 06:48 risk_state slot (scripts/score_r2.py) runs the same refresh()
again as a retry.

Usage: python3 scripts/build_risk.py
Exit 0 when the key and the results file are written; 3 when the card is refused.
"""

import json
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from regime_tester import risk_card  # noqa: E402
from regime_tester.derivatives import market_measures  # noqa: E402
from regime_tester.results_io import write_result  # noqa: E402
from dashboard_io import clean, write_key  # noqa: E402

PANEL = risk_card.PANEL
KEY = risk_card.KEY
RESULTS = risk_card.RESULTS


def refresh():
    """Build the card once, check it and write the key. Returns (card, facts about the run).

    Exits 3 after a RISK-CARD-REFUSED line, with nothing written, when check_card finds a disagreement.
    """
    panel = risk_card.load_panel(PANEL)
    since = risk_card.prior_since(KEY, RESULTS)
    card, _ = risk_card.build_card(panel, market_measures(), since)
    problems = risk_card.check_card(card)
    if problems:
        print(f"RISK-CARD-REFUSED as_of {card['as_of']}: {'; '.join(problems)}; nothing written")
        sys.exit(3)
    write_key(KEY, card)
    return card, {"panel_rows": int(len(panel)), "paper_since_kept": since is not None}


def main():
    card, facts = refresh()
    path = write_result("risk_daily", clean({**card, **facts}), inputs=risk_card.input_paths(ROOT))
    unavailable = [item["name"] for item in card["inputs"] if not item["available"]]
    print(json.dumps({
        "results": os.path.relpath(path, ROOT), "as_of": card["as_of"], "state": card["state"],
        "dial": card["dial"], "vol_scalar": round(card["vol_scalar"], 4), "days_in_state": card["days_in_state"],
        "rules_fired": card["rules_fired"], "paper": card["paper"], "unavailable": len(unavailable),
        "stale": [item["name"] for item in card["inputs"] if item["stale"]],
    }))


if __name__ == "__main__":
    main()
