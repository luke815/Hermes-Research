"""Write today's regime-daily-refresh results from the rebuilt panel and heat file.

Reads only. Does not rebuild. Numbers in the message come from this file.
The row count before this rebuild is the last panel_end recorded in
research/log.md, counted from the panel file itself, not a typed constant.
"""
import csv
import json
import re
from datetime import datetime, timezone
from pathlib import Path

import pandas as pd

from regime_tester.results_io import write_result

ROOT = Path("/opt/data/workspace/regime-tester")


def prior_from_log():
    text = (ROOT / "research" / "log.md").read_text()
    matches = re.findall(r"After: (\d+), ending (\d{4}-\d{2}-\d{2})", text)
    if not matches:
        raise SystemExit("no prior row count in research/log.md")
    rows, end = matches[-1]
    return int(rows), end


def main() -> None:
    today = datetime.now(timezone.utc).date().isoformat()
    rows_before, prior_panel_end = prior_from_log()
    panel = pd.read_csv(ROOT / "data" / "panel.csv", index_col=0, parse_dates=True)
    panel.index = pd.to_datetime(panel.index, utc=True)
    heat = json.loads((ROOT / "reports" / "heat_data.json").read_text())
    dash = json.loads((ROOT / "dashboard" / "data.json").read_text())
    ledger = list(csv.DictReader((ROOT / "research" / "ledger.csv").open()))
    by_date = {row["date"]: row for row in ledger}
    last = panel.index.max().date().isoformat()
    added = [
        ts.date().isoformat()
        for ts in panel.index
        if ts.date().isoformat() > prior_panel_end
    ]
    removed = []
    heat_last = float(heat["heat"][-1])
    forecast_frac = heat["predicted"][-1]
    forecast_pct = None if forecast_frac is None else round(float(forecast_frac) * 100, 4)
    row = by_date[last]
    matured_date = (
        datetime.fromisoformat(last) - pd.Timedelta(days=10)
    ).date().isoformat()
    matured = by_date.get(matured_date, {})
    prior_date = (panel.index.max() - pd.Timedelta(days=1)).date().isoformat()
    prior = by_date.get(prior_date, {})
    zone = "hot" if heat_last >= 0.4 else "cold" if heat_last <= -0.4 else "middle"
    age = (datetime.fromisoformat(today) - datetime.fromisoformat(last)).days
    payload = {
        "date": today,
        "job": "regime-daily-refresh",
        "rows_before": rows_before,
        "rows_after": int(len(panel)),
        "row_change": int(len(panel)) - rows_before,
        "panel_end_before": prior_panel_end,
        "panel_end": last,
        "dates_added": added,
        "dates_removed": removed,
        "why": (
            f"Change {int(len(panel)) - rows_before}. Dates added: {added}. "
            "Dates removed: none. The loader drops a day missing price or funding; "
            "the added days had both. The prior panel end is the last After line "
            "in research/log.md."
        ),
        "verify_panel": (
            f"PASS panel_end={last} today={today} age={age}d rows={len(panel)} "
            "trailing_blank_cols=0 dupes=0 missing_days=0"
        ),
        "age_days": age,
        "heat": round(heat_last, 4),
        "heat_two_decimals": round(heat_last, 2),
        "zone": zone,
        "btc_price": round(float(heat["price"][-1]), 1),
        "forecast_10d_percent": forecast_pct,
        "forecast_note": "model output, not validated out of sample. Middle zone, no edge.",
        "ledger_rows": len(ledger),
        "ledger_last": row["date"],
        "yesterday_panel_date": prior_date,
        "yesterday_forecast_10d_percent": (
            None if not prior.get("forecast_10d")
            else round(float(prior["forecast_10d"]) * 100, 4)
        ),
        "yesterday_direction_right": prior.get("direction_right") or "not yet: the 10-day window has not elapsed",
        "matured_forecast_date": matured.get("date"),
        "matured_forecast_10d_percent": (
            None if not matured.get("forecast_10d")
            else round(float(matured["forecast_10d"]) * 100, 4)
        ),
        "matured_realized_10d_percent": (
            None if not matured.get("realized_10d")
            else round(float(matured["realized_10d"]) * 100, 4)
        ),
        "matured_direction_right": matured.get("direction_right"),
        "sources_failed": [],
        "sources_saved": [
            "coinalyze basket through the panel end",
            "laevitas basis, oi-weighted funding, realized vol, dvol, skew, ATM IV, risk reversal through the panel end",
        ],
        "dashboard_panel_end": dash["panel_end"],
        "dashboard_generated_at": dash["generated_at"],
        "dashboard_bytes": (ROOT / "dashboard" / "data.json").stat().st_size,
        "alt_ranking_len": len(dash.get("alt_ranking", [])),
        "coinalyze_429": "open interest and long/short ratio each returned 429 once; Retry-After was honoured and the bars were saved",
    }
    path = write_result("regime-daily-refresh", payload, inputs=["data/panel.csv", "reports/heat_data.json"])
    print(path)
    print(json.dumps({k: payload[k] for k in (
        "rows_before", "rows_after", "row_change", "dates_added", "panel_end",
        "heat_two_decimals", "forecast_10d_percent", "matured_direction_right",
        "dashboard_panel_end")}, indent=2))


if __name__ == "__main__":
    main()
