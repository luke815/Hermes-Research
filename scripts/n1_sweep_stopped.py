"""Record whether each registered sweep daemon is disabled and not running.

Reads procmgr and ops/daemons.log. Writes one results file and nothing else.
A sweep that is running, or not disabled, is recorded as such: the caller
reopens the item rather than writing a Done mark.
"""

import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import procmgr  # noqa: E402
from regime_tester.results_io import write_result  # noqa: E402

ROOT = procmgr.ROOT
DEFAULT = os.path.join(ROOT, "ops", "daemons.default.json")
LOG = os.path.join(ROOT, "ops", "daemons.log")


def sweep_names(registry_path=DEFAULT):
    """Sweep daemons are the registered names whose command runs sweep_xs.py."""
    with open(registry_path) as handle:
        registry = json.load(handle)
    names = []
    for name, spec in registry.items():
        cmd = spec.get("cmd") or []
        if any(str(part).endswith("sweep_xs.py") for part in cmd):
            names.append(name)
    return names


def disable_lines(name, log_path=LOG):
    """The DISABLE lines procmgr wrote for this name, newest last."""
    if not os.path.isfile(log_path):
        return []
    prefix = f"DISABLE {name}:"
    with open(log_path) as handle:
        return [line.rstrip("\n") for line in handle if prefix in line]


def record(name):
    return {
        "name": name,
        "disabled": bool(procmgr.is_disabled(name)),
        "running": bool(procmgr.is_running(name)),
        "disable_line": disable_lines(name)[-1] if disable_lines(name) else None,
    }


def main():
    names = sweep_names()
    rows = [record(name) for name in names]
    stopped = all(row["disabled"] and not row["running"] for row in rows) and bool(rows)
    payload = {
        "item": "N1",
        "sweep_names": names,
        "daemons": rows,
        "disabled": all(row["disabled"] for row in rows) and bool(rows),
        "running": any(row["running"] for row in rows),
        "stopped": stopped,
    }
    path = write_result(
        "n1_sweep_stopped",
        payload,
        inputs=["ops/daemons.log", "ops/disabled", "ops/daemons.default.json"],
    )
    print(path)
    print("disabled", payload["disabled"], "running", payload["running"], "stopped", stopped)
    for row in rows:
        print(row["name"], "disabled", row["disabled"], "running", row["running"])
    if not names:
        print("no sweep daemon in the registry")
    return 0 if stopped else 2


if __name__ == "__main__":
    sys.exit(main())
