"""Probe the futures annualized basis route and compare it to the saved series.

N10 names /historical/futures/futures_annualized_basis/{BTC,ETH}/<tenor>.
The saved files are a cross-venue mean, not tenor columns, so the tenor is
chosen only when the route's rows have the same shape. One window, recorded
through write_result. Nothing is written under data/raw.
"""

import json
import os
import statistics
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import rate_budget  # noqa: E402
from regime_tester.results_io import write_result  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
BASE = "https://api.laevitas.ch"
TENORS = ("7", "30", "60", "90")
DAY = 86_400_000


def day_of(stamp):
    stamp = int(stamp)
    if stamp > 10_000_000_000:
        stamp //= 1000
    return datetime.fromtimestamp(stamp, timezone.utc).date().isoformat()


def midnight(stamp):
    stamp = int(stamp)
    return stamp > 10_000_000_000 and stamp % DAY == 0


def saved_rows(token):
    rows = []
    for path in sorted((ROOT / "data" / "raw").glob(f"basis_{token.lower()}*.json")):
        try:
            payload = json.loads(path.read_text())
        except (OSError, json.JSONDecodeError):
            continue
        if isinstance(payload, list):
            rows.extend(payload)
    return rows


def venue_keys(rows):
    keys = set()
    for row in rows:
        if isinstance(row, dict):
            keys.update(k for k, v in row.items() if k != "date" and isinstance(v, (int, float)))
    return keys


def row_mean(row):
    vals = [v for k, v in row.items() if k != "date" and isinstance(v, (int, float))]
    return None if not vals else sum(vals) / len(vals)


def saved_by_day(rows, last_n=30):
    by_day = {}
    for row in rows:
        if isinstance(row, dict) and row.get("date"):
            by_day[day_of(row["date"])] = row
    days = sorted(by_day)[-last_n:]
    return {day: by_day[day] for day in days}


def describe(rows):
    """Shape only: type, date form, keys, and a median. No row is copied out."""
    if not isinstance(rows, list) or not rows:
        return {"type": type(rows).__name__, "rows": 0 if isinstance(rows, list) else None}
    sample = rows[-1] if isinstance(rows[-1], dict) else {}
    dates = [row.get("date") for row in rows if isinstance(row, dict)]
    numeric = [k for k, v in sample.items() if k != "date" and isinstance(v, (int, float))]
    means = [row_mean(row) for row in rows if isinstance(row, dict)]
    means = [v for v in means if v is not None]
    return {
        "type": "list",
        "rows": len(rows),
        "keys": sorted(sample),
        "numeric_keys": sorted(numeric),
        "date_is_int": all(isinstance(v, int) for v in dates),
        "date_midnight_utc": all(isinstance(v, int) and midnight(v) for v in dates),
        "first": day_of(dates[0]) if dates and isinstance(dates[0], int) else None,
        "last": day_of(dates[-1]) if dates and isinstance(dates[-1], int) else None,
        "median": statistics.median(means) if means else None,
    }


def compare(route_rows, saved):
    """Whether the route restates the saved series. A tenor route does not."""
    route = describe(route_rows)
    recent = saved_by_day(saved)
    saved_venues = venue_keys(recent.values())
    route_keys = set(route.get("numeric_keys") or [])
    overlap = sorted(route_keys & saved_venues)
    saved_means = [row_mean(row) for row in recent.values()]
    saved_means = [v for v in saved_means if v is not None]
    saved_median = statistics.median(saved_means) if saved_means else None
    route_median = route.get("median")
    band = None
    if saved_median not in (None, 0) and route_median is not None:
        band = abs(route_median - saved_median) / abs(saved_median)
    return {
        "saved_rows": len(saved),
        "saved_recent_days": len(recent),
        "saved_last": max(recent) if recent else None,
        "saved_venues": sorted(saved_venues),
        "saved_recent_median": saved_median,
        "route": route,
        "venue_overlap": overlap,
        "median_abs_ratio": band,
        "matches_saved_shape": bool(overlap) and route.get("type") == "list",
    }


def fetch(token, tenor, start, end, getter=None):
    url = (f"{BASE}/historical/futures/futures_annualized_basis/{token}/{tenor}"
           f"?start={start}&end={end}&granularity=1d&page=1&limit=100")
    getter = getter or rate_budget.get_json
    for line in open("/opt/data/.env"):
        if line.startswith("LAEVITAS_API_KEY="):
            api_key = line.split("=", 1)[1].strip().strip("\"'")
            break
    else:
        raise SystemExit("LAEVITAS_API_KEY missing")
    body = getter(url, {"apikey": api_key, "User-Agent": "Mozilla/5.0"}, timeout=60, allowance="laevitas")
    data = body.get("data", body) if isinstance(body, dict) else body
    return data.get("items", data) if isinstance(data, dict) else data


def probe(today, getter=None):
    end = (datetime.strptime(today, "%Y-%m-%d").date() - timedelta(days=1)).isoformat()
    start = (datetime.strptime(end, "%Y-%m-%d").date() - timedelta(days=29)).isoformat()
    out = {"today": today, "window": [start, end], "tenors": {}}
    for token in ("BTC", "ETH"):
        saved = saved_rows(token)
        out["tenors"][token] = {}
        for tenor in TENORS:
            try:
                rows = fetch(token, tenor, start, end, getter)
                error = None
            except Exception as exc:  # one tenor failing is a finding, not a stop
                rows, error = None, f"{type(exc).__name__}: {exc}"[:200]
            found = compare(rows or [], saved)
            found["error"] = error
            out["tenors"][token][tenor] = found
    matched = [f"{token}/{tenor}" for token, tenors in out["tenors"].items()
               for tenor, found in tenors.items() if found.get("matches_saved_shape")]
    out["matched_tenors"] = matched
    out["route_matches_saved_series"] = bool(matched)
    return out


def main():
    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    payload = probe(today)
    path = write_result("n10_basis_probe", payload, inputs=["data/raw", "data/laevitas/INVENTORY.md"])
    print(path)
    print(json.dumps({"matched": payload["matched_tenors"],
                      "window": payload["window"]}, indent=1))


if __name__ == "__main__":
    main()
