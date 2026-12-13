"""Split the saved basis files into venue rows and tenor rows.

The first probe compared the route to every saved row at once, and the saved
files hold both shapes. This reads the same files and records each shape's
last day, venues and median on its own. No network, nothing written under data/raw.
"""

import json
import os
import statistics
import sys
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from regime_tester.results_io import write_result  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
DAY = 86_400_000


def day_of(stamp):
    stamp = int(stamp)
    if stamp > 10_000_000_000:
        stamp //= 1000
    return datetime.fromtimestamp(stamp, timezone.utc).date().isoformat()


def row_keys(row):
    return sorted(k for k, v in row.items() if k != "date" and isinstance(v, (int, float)))


def shape_of(keys):
    """Venue rows name exchanges. Tenor rows name day counts. A mix is neither."""
    if keys and all(k.isalpha() for k in keys):
        return "venue"
    if keys and all(k.isdigit() for k in keys):
        return "tenor"
    return "other"


def split(rows):
    groups = {"venue": [], "tenor": [], "other": []}
    for row in rows:
        if isinstance(row, dict) and isinstance(row.get("date"), int):
            groups[shape_of(row_keys(row))].append(row)
    return groups


def summarize(rows):
    if not rows:
        return {"rows": 0}
    by_day = {}
    for row in rows:
        by_day[day_of(row["date"])] = row
    days = sorted(by_day)
    recent = [by_day[day] for day in days[-30:]]
    means = []
    keys = set()
    for row in recent:
        vals = [v for k, v in row.items() if k != "date" and isinstance(v, (int, float))]
        keys.update(k for k, v in row.items() if k != "date" and isinstance(v, (int, float)))
        if vals:
            means.append(sum(vals) / len(vals))
    return {
        "rows": len(rows),
        "days": len(days),
        "first": days[0],
        "last": days[-1],
        "keys": sorted(keys),
        "recent_median": statistics.median(means) if means else None,
    }


def read(token):
    rows = []
    for path in sorted((ROOT / "data" / "raw").glob(f"basis_{token.lower()}*.json")):
        try:
            payload = json.loads(path.read_text())
        except (OSError, json.JSONDecodeError):
            continue
        if isinstance(payload, list):
            rows.extend(row for row in payload if isinstance(row, dict))
    return rows


def main():
    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    payload = {"item": "N10", "today": today, "tokens": {}}
    for token in ("btc", "eth"):
        groups = split(read(token))
        payload["tokens"][token] = {name: summarize(rows) for name, rows in groups.items()}
    path = write_result("n10_basis_shapes", payload, inputs=["data/raw"])
    print(path)
    print(json.dumps(payload["tokens"], indent=1))


if __name__ == "__main__":
    main()
