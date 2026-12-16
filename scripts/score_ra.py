"""R-A regime occupancy, from PREREG_RA.md. Occupancy only; no cell is scored.

Regimes are known at the prior close. Vol is the trailing 30-day realized vol
of BTC, ranked in fifths of its trailing 365 days. Trend is the close against
the 200-day mean, with that mean's 20-day slope. A day is scored only when
both agree; mixed days are "other".
"""

import math
import os
import sys

import numpy as np
import pandas as pd

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from regime_tester.periods import assign_period  # noqa: E402
from regime_tester.results_io import write_result  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PANEL = os.path.join(ROOT, "data", "panel.csv")
VOL_WINDOW = 30
RANK_WINDOW = 365
MEAN_WINDOW = 200
SLOPE_WINDOW = 20
PERSIST_DAYS = 14
REGIMES = ("calm-up", "calm-down", "wild-up", "wild-down", "other")


def realized_vol(close, window=VOL_WINDOW):
    """Trailing realized vol ending at the prior close. Early bars stay empty."""
    log_ret = np.log(close / close.shift(1))
    return log_ret.rolling(window, min_periods=window).std().shift(1)


def vol_fifth(vol, window=RANK_WINDOW):
    """Fifth of the trailing window, from values strictly before the bar. 1 is the lowest."""
    def fifth(values):
        history = values[:-1]
        history = history[~np.isnan(history)]
        if len(history) < window:
            return np.nan
        today = values[-1]
        if np.isnan(today):
            return np.nan
        return float(min(5, np.floor(np.sum(history <= today) / len(history) * 5) + 1))

    return vol.rolling(window + 1, min_periods=window + 1).apply(fifth, raw=True)


def trend_state(close, mean_window=MEAN_WINDOW, slope_window=SLOPE_WINDOW):
    """Above or below the 200-day mean, and whether that mean rose over 20 days.

    Both use the prior close, so a price after day t cannot move day t.
    """
    past = close.shift(1)
    mean = past.rolling(mean_window, min_periods=mean_window).mean()
    slope = mean - mean.shift(slope_window)
    above = past > mean
    rising = slope > 0
    return above, rising, mean, slope


def label(fifth, above, rising):
    calm = fifth.isin([1, 2])
    wild = fifth.isin([4, 5])
    out = pd.Series("other", index=fifth.index, dtype="object")
    out[calm & above & rising] = "calm-up"
    out[calm & ~above & ~rising] = "calm-down"
    out[wild & above & rising] = "wild-up"
    out[wild & ~above & ~rising] = "wild-down"
    out[fifth.isna() | above.isna() | rising.isna()] = pd.NA
    return out


def episodes(labels):
    """A run of the same named regime is one episode. Empty days break a run."""
    counts = {name: 0 for name in REGIMES}
    previous = None
    for value in labels:
        if pd.isna(value):
            previous = None
            continue
        if value != previous:
            counts[value] += 1
        previous = value
    return counts


def persistence(labels, days=PERSIST_DAYS):
    """Share of named days still in the same regime `days` later. Empty stays empty."""
    later = labels.shift(-days)
    named = labels.notna()
    same = named & (labels == later)
    out = {}
    for name in REGIMES:
        mask = labels == name
        n = int(mask.sum())
        out[name] = {"n": n, "same": int((mask & same).sum()),
                     "rate": float((mask & same).sum() / n) if n else None}
    return out


def occupancy(close):
    vol = realized_vol(close)
    fifth = vol_fifth(vol)
    above, rising, mean, slope = trend_state(close)
    labels = label(fifth, above, rising)
    frame = pd.DataFrame({
        "vol": vol, "fifth": fifth, "above": above, "rising": rising,
        "mean": mean, "slope": slope, "regime": labels,
    })
    frame["period"] = assign_period(frame.index)
    rows = []
    for period in ("train", "validation", "test"):
        part = frame[frame["period"] == period]
        named = part["regime"].dropna()
        total = int(len(part))
        for name in REGIMES:
            n = int((named == name).sum())
            rows.append({
                "period": period,
                "regime": name,
                "days": n,
                "share": float(n / total) if total else None,
                "episodes": episodes(part["regime"])[name],
                "persistence_14d": persistence(part["regime"])[name]["rate"],
                "persistence_n": persistence(part["regime"])[name]["n"],
            })
    return frame, rows


def main():
    panel = pd.read_csv(PANEL, index_col=0, parse_dates=True)
    close = panel["btc_price"].astype(float)
    close.index = pd.to_datetime(close.index, utc=True)
    frame, rows = occupancy(close.dropna())
    last = frame.dropna(subset=["regime"]).iloc[-1]
    payload = {
        "item": "N7",
        "prereg": "research/outside/PREREG_RA.md",
        "scored_cells": False,
        "panel_end": close.dropna().index.max().date().isoformat(),
        "rows": rows,
        "current": {
            "date": last.name.date().isoformat(),
            "regime": last["regime"],
            "fifth": None if pd.isna(last["fifth"]) else int(last["fifth"]),
            "above": bool(last["above"]),
            "rising": bool(last["rising"]),
        },
        "note": "Occupancy only. No cell is scored until the owner has read this table.",
    }
    path = write_result("ra_regimes", payload, inputs=["data/panel.csv"])
    print(path)
    print("panel_end", payload["panel_end"], "current", payload["current"]["date"], payload["current"]["regime"])
    for row in rows:
        print(row["period"], row["regime"], "days", row["days"], "episodes", row["episodes"],
              "persist", row["persistence_14d"])


if __name__ == "__main__":
    main()
