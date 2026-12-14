"""Record why the daily panel rebuild stopped, and what a rebuild now produces.

Reads the recover record for the day and the panel the rebuild wrote. Writes
nothing else.
"""
import json
import os
import sys
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from regime_tester.results_io import write_result  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]


def main() -> None:
    today = datetime.now(timezone.utc).date().isoformat()
    recover = json.loads((ROOT / "results" / f"{today}_recover.json").read_text())
    panel_step = next(s for s in recover["steps"] if s["step"] == "panel")
    last = None
    with open(ROOT / "data" / "panel.csv") as handle:
        for line in handle:
            day = line.split(",", 1)[0][:10]
            if day[:2] == "20":
                last = day
    payload = {
        "item": "N0",
        "today": today,
        "recover_written_utc": recover["written_utc"],
        "panel_step_ok": panel_step["ok"],
        "panel_step_detail": panel_step["detail"],
        "panel_end_before": recover["panel_end"],
        "panel_end_after_rebuild": last,
    }
    path = write_result(
        "n0_panel_keyerror",
        payload,
        inputs=["data/panel.csv", f"results/{today}_recover.json"],
    )
    print(path)
    print(json.dumps(payload))


if __name__ == "__main__":
    main()
