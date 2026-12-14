"""Record whether the done_check audit still lists N1.

N0c is done only when that audit no longer names N1. This script runs the
same audit the item names and writes one results file. It does not mark
N1 done, edit the backlog, or touch a daemon.
"""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import done_check  # noqa: E402
from regime_tester.results_io import write_result  # noqa: E402

ITEM = "N1"
MISSING = "marked Done in the backlog with no done_check record"


def n1_lines(violations):
    """Audit lines that name N1, and nothing else."""
    return [line for line in violations if line.startswith(f"{ITEM}:")]


def main():
    violations = done_check.audit()
    named = n1_lines(violations)
    payload = {
        "item": "N0c",
        "audit_lines": len(violations),
        "n1_lines": named,
        "lists_n1": bool(named),
        "missing_record": any(MISSING in line for line in named),
    }
    path = write_result(
        "n0c_audit",
        payload,
        inputs=["research/backlog.md", "ops/done_checks"],
    )
    print(path)
    print("lists_n1", payload["lists_n1"], "n1_lines", len(named), "audit_lines", payload["audit_lines"])
    for line in named:
        print(line)
    return 0 if not payload["lists_n1"] else 2


if __name__ == "__main__":
    sys.exit(main())
