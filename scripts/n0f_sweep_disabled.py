"""Record whether sweep_xs is disabled and not alive, for N0f.

N0f's done-when names the procmgr status line and the next n0_check file.
This script reads procmgr the same way n0_check.daemons does, and writes
one results file. It does not disable, start, or delete anything.
"""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import n0_check  # noqa: E402
from regime_tester.results_io import write_result  # noqa: E402

NAME = "sweep_xs"


def sweep_row(status=None):
    """The sweep_xs lists n0_check would write, from a daemon status dict."""
    status = n0_check.daemons() if status is None else status
    return {
        "name": NAME,
        "in_disabled": NAME in status.get("disabled", []),
        "in_alive": NAME in status.get("alive", []),
        "disabled": status.get("disabled", []),
        "alive": status.get("alive", []),
    }


def stopped(row):
    """True only when the name is under disabled and not under alive."""
    return bool(row.get("in_disabled")) and not row.get("in_alive")


def main():
    row = sweep_row()
    payload = {
        "item": "N0f",
        "name": NAME,
        "in_disabled": row["in_disabled"],
        "in_alive": row["in_alive"],
        "disabled": row["disabled"],
        "alive": row["alive"],
        "stopped": stopped(row),
    }
    path = write_result(
        "n0f_sweep_disabled",
        payload,
        inputs=["ops/disabled", "ops/daemons.default.json"],
    )
    print(path)
    print(
        NAME,
        "in_disabled", payload["in_disabled"],
        "in_alive", payload["in_alive"],
        "stopped", payload["stopped"],
    )
    return 0 if payload["stopped"] else 2


if __name__ == "__main__":
    sys.exit(main())
