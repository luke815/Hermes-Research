"""Read the ls_board unstamped reason the recover record already holds.

N0g asks for the reason in the unstamped file written by the first recover
on the merged code, posted beside that recover's ls_board line. Both are
read here. The script writes nothing else.
"""

import json
import os
import sys
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from regime_tester.results_io import write_result  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent


def reason_of(record):
    """The unstamped_reason field, or None when the file has no such field."""
    if not isinstance(record, dict):
        return None
    return record.get("unstamped_reason")


def ls_board_line(recover):
    """The ls_board step from a recover record, or None when that step is absent."""
    steps = recover.get("steps") if isinstance(recover, dict) else None
    if not isinstance(steps, list):
        return None
    for step in steps:
        if isinstance(step, dict) and step.get("step") == "ls_board":
            return step
    return None


def main():
    today = datetime.now(timezone.utc).date().isoformat()
    unstamped = ROOT / "results" / f"{today}_ls_board.unstamped.json"
    recover_path = ROOT / "results" / f"{today}_recover.json"
    stamped = ROOT / "results" / f"{today}_ls_board.json"
    record = json.loads(unstamped.read_text()) if unstamped.exists() else None
    recover = json.loads(recover_path.read_text())
    line = ls_board_line(recover)
    payload = {
        "item": "N0g",
        "today": today,
        "unstamped_file": str(unstamped.relative_to(ROOT)) if unstamped.exists() else None,
        "unstamped_reason": reason_of(record),
        "recover_file": str(recover_path.relative_to(ROOT)),
        "ls_board_step": line,
        "ls_board_ok": None if line is None else bool(line.get("ok")),
        "stamped_file": str(stamped.relative_to(ROOT)) if stamped.exists() else None,
        "stamped_exists": stamped.exists(),
    }
    path = write_result("n0g_unstamped", payload, inputs=[
        str(recover_path.relative_to(ROOT)),
        "scripts/alt_ls_board.py",
    ])
    print(path)
    print(json.dumps({"unstamped_reason": payload["unstamped_reason"],
                      "ls_board": line}, indent=1))


if __name__ == "__main__":
    main()
