"""Record that sweep_xs is disabled, which is what blocks X1's rate clause.

X1 is done when ops/sweep_status shows cells per hour above 5,000. N1 retired
the sweep on 2026-11-26 and N0f disabled sweep_xs, so the rate cannot be
produced. This script reads the registry and writes the reading. It does not
enable, start or delete anything.
"""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import n0_check  # noqa: E402
from regime_tester.results_io import write_result  # noqa: E402

NAME = "sweep_xs"


def reading(status=None):
    status = n0_check.daemons() if status is None else status
    return {
        "name": NAME,
        "in_disabled": NAME in status.get("disabled", []),
        "in_alive": NAME in status.get("alive", []),
        "disabled": status.get("disabled", []),
        "alive": status.get("alive", []),
    }


def blocked_on_retirement(row):
    return bool(row.get("in_disabled")) and not row.get("in_alive")


def main():
    row = reading()
    payload = {"item": "X1", **row, "blocked_on_retirement": blocked_on_retirement(row)}
    path = write_result("x1_sweep_retired", payload, inputs=["ops/daemons.log", "ops/disabled"])
    print(f"disabled {row['in_disabled']} alive {row['in_alive']} blocked {payload['blocked_on_retirement']}")
    print(path)


if __name__ == "__main__":
    main()
