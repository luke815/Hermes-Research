"""Analogs, the paper track and the transitions for the risk dial.

The ten most recent dates in the same state, with the blend's return over the next 10 and 30 days. The paper track
starts the day the risk key first existed and is the dial times the blend's realized return. A state change is
recorded with the date and the two states. The functions are regime_tester.risk_card's, and the card that carries
them is written only by scripts/build_risk.py; this script records the same readings in its results file.

The paper track's start is the one already in the key (or, when the key has none, in the newest recorded card,
results/<date>_risk_daily.json) and never moves. Until 2026-12-17 it was set to the key's as_of on every run, and
score_r2 moved that as_of every day, so the track restarted at zero each time.
"""

import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from regime_tester.derivatives import market_measures  # noqa: E402
from regime_tester.results_io import write_result  # noqa: E402
from regime_tester.risk_card import (  # noqa: E402
    KEY, PANEL, RESULTS, build_card, input_paths, load_panel, prior_since, transitions,
)


def main():
    panel = load_panel(PANEL)
    card, walked = build_card(panel, market_measures(), prior_since(KEY, RESULTS))
    changes = transitions(walked["state"])
    since = card["paper"]["since"]
    posted = [row for row in changes if row["date"] > since]
    payload = {
        "item": "R5",
        "as_of": card["as_of"],
        "state_changes_since_key": len(posted),
        "post_pending": len(posted) == 0,
        "state": card["state"],
        "analogs": card["analogs"],
        "analog_count": len(card["analogs"]),
        "transitions": len(changes),
        "last_transition": changes[-1] if changes else None,
        "paper": card["paper"],
    }
    path = write_result("r5_live", payload, inputs=input_paths(ROOT))
    print(path)
    print(len(card["analogs"]), len(changes), card["paper"])


if __name__ == "__main__":
    main()
