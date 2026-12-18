"""The R2 daily reading: state, dial and the rules that set it.

The state machine is regime_tester.risk, which follows research/RISK_REGIME.md section 2. This script is a thin
call of scripts/build_risk.py's refresh(): one readings frame from data/panel.csv and the derivatives store, one
walk with the five-day hysteresis and the vol scalar, and the whole risk key written from it. Until 2026-12-17 it
ran the state machine on the raw panel and laid state, dial and rules over a key other scripts had written on other
days, with a vol scalar read from a panel row that has no volatility column. The scheduler runs it at 06:48, after
recover's refresh has written the same card, so the slot is a retry, not a second computation. The results file is
written by this script, with the payload keys it always had.
"""

import json
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from regime_tester import risk_card  # noqa: E402
from regime_tester.results_io import write_result  # noqa: E402
import build_risk  # noqa: E402


def main():
    card, facts = build_risk.refresh()
    with open(os.path.join(ROOT, "scripts", "scheduler.py")) as handle:
        scheduler = handle.read()
    slot = '"name": "risk_state", "at": "06:48", "script": "scripts/score_r2.py"'
    payload = {
        "item": "R2",
        "as_of": card["as_of"],
        "scheduler_slot": slot in scheduler,
        "state": card["state"],
        "dial": card["dial"],
        "days_in_state": card["days_in_state"],
        "changed_on": card["changed_on"],
        "rules_fired": card["rules_fired"],
        "vol_scalar": card["vol_scalar"],
        "emergency_cut": card["emergency_cut"],
        "panel_rows": facts["panel_rows"],
        "breadth_used": False,  # the state machine does not read breadth; wiring it is the owner's decision
    }
    path = write_result("r2_state", payload, inputs=risk_card.input_paths(ROOT))
    print(path)
    print(json.dumps({k: payload[k] for k in (
        "as_of", "state", "dial", "rules_fired", "vol_scalar")}))


if __name__ == "__main__":
    main()
