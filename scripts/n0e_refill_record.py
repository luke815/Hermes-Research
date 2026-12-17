"""N0e: record the panel_xs refill as it stands, reading the files the scheduler and recover wrote.

A research run does not pull, so this script reads and writes nothing but the record.
"""

import json
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from regime_tester.results_io import write_result

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
RESULTS = os.path.join(ROOT, "results")
SLOT = re.compile(r"^(\d{4}-\d{2}-\d{2})T(\d{2})_refill_panel_xs\.json$")


def load(path):
    with open(path) as handle:
        return json.load(handle)


def last_slot():
    """The newest hourly refill record by its slot time, not by file mtime."""
    found = []
    for name in os.listdir(RESULTS):
        match = SLOT.match(name)
        if match:
            found.append((match.group(1) + "T" + match.group(2), os.path.join(RESULTS, name)))
    if not found:
        return None, None
    slot, path = max(found)
    return slot, path


def read_state(day="2026-12-17"):
    """The newest refill slot and the recover's ls_board key, read from disk."""
    slot, path = last_slot()
    slot_record = load(path)
    recover = load(os.path.join(RESULTS, f"{day}_recover.json"))
    ls_board = load(os.path.join(ROOT, "dashboard", "keys", "ls_board.json"))
    ls_step = next(step for step in recover["steps"] if step["step"] == "ls_board")
    rows = (ls_board.get("longs") or []) + (ls_board.get("shorts") or [])
    history = ls_board.get("history") or {}
    return {
        "last_slot": slot,
        "last_slot_file": os.path.relpath(path, ROOT),
        "last_slot_ok": (slot_record.get("result") or {}).get("ok"),
        "last_slot_exit": (slot_record.get("result") or {}).get("exit"),
        "last_slot_tail": (slot_record.get("result") or {}).get("tail"),
        "recover_ls_board_ok": ls_step.get("ok"),
        "recover_ls_board_exit": ls_step.get("exit"),
        "ls_board_as_of": ls_board.get("as_of"),
        "ls_board_rows": len(rows),
        "ls_board_rs7_rows": sum(1 for row in rows if isinstance(row, dict) and row.get("rs7") is not None),
        "ls_board_history_last_week": history.get("last_week"),
    }


def main():
    payload = read_state()
    out = write_result(
        "n0e_refill", payload,
        inputs=["results/2026-12-17T19_refill_panel_xs.json",
                "results/2026-12-17_recover.json",
                "dashboard/keys/ls_board.json"])
    print(out)


if __name__ == "__main__":
    main()
