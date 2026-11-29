"""Score the three weekly-round cells on the full panel, not the train cache.

Cells as written in research/generated.md items 36, 37 and 38, commit
e10a66b. The indicator cache the sweep wrote ends at the train cutoff, so
scoring from it reports empty held-out periods. This reads the panel files
for the same 234 names, rebuilds each measure the way regime_tester/indicators.py
builds it, applies the registered transform, and lags it one bar.

rel_3 and rel_1 equal ret_3 and ret_1 inside a same-day rank: subtracting
BTC's return from every name on one date cancels in the spread, so the
spread scored is the absolute one and the payload says so. The net is the
sweep's own, the thin-tier round trip, with no funding carry, because the
panel has no USD open interest for the live names.

A price change after day t must leave the signal at t unchanged, and that
check is in the results file. This does not pull and it does not write a
confirmation row.
"""

import json
import os
import sys

_SITE = "/opt/data/.local/lib/python3.14/site-packages"
if _SITE not in sys.path:
    sys.path.insert(0, _SITE)

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import numpy as np  # noqa: E402
import pandas as pd  # noqa: E402
from ta.momentum import RSIIndicator, TSIIndicator  # noqa: E402
from ta.trend import MACD  # noqa: E402

from regime_tester.confirm import (  # noqa: E402
    TEST_START, TRAIN_END, VALIDATION_END, VALIDATION_START,
)
from regime_tester.factors import build_factors  # noqa: E402
from regime_tester.heat import COMPONENTS  # noqa: E402
from regime_tester.pit import apply_listing_mask  # noqa: E402
from regime_tester.results_io import write_result  # noqa: E402
from regime_tester.vectorized import transform_column, transform_matrix  # noqa: E402

CACHE = "data/panel_xs_cache/indicators_91ee884150ff50aa_4953200eab4e_v3.csv"
PANEL_XS = "data/panel_xs_laevitas"
PANEL = "data/panel.csv"
PREREG = "e10a66b3c844ab35e3c82f83c5834d25c3ee7f14"
COST = 2 * 15 / 10_000
MIN_NAMES = 20
MIN_INDEPENDENT = 40
T_BAR = 2.0
PERIODS = (
    ("train", "2010-01-01", str(TRAIN_END.date())),
    ("validation", str(VALIDATION_START.date()), str(VALIDATION_END.date())),
    ("test", str(TEST_START.date()), "9999-12-31"),
)
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

CELLS = (
    {
        "item": "W36",
        "name": "w36_tsi",
        "cell": "tsi|xs_rank|above|80|rel_3|pit_cross_section|none|daily",
        "measure": "tsi",
        "transform": "xs_rank",
        "direction": "above",
        "threshold": 80.0,
        "horizon": 3,
        "target_note": (
            "rel_3 equals ret_3 inside a same-day rank: subtracting BTC's "
            "return from every name on one date cancels in the spread"
        ),
    },
    {
        "item": "W37",
        "name": "w37_rsi_14",
        "cell": "rsi_14|xs_rank|above|90|rel_1|pit_cross_section|none|daily",
        "measure": "rsi_14",
        "transform": "xs_rank",
        "direction": "above",
        "threshold": 90.0,
        "horizon": 1,
        "target_note": (
            "rel_1 equals ret_1 inside a same-day rank: subtracting BTC's "
            "return from every name on one date cancels in the spread"
        ),
    },
    {
        "item": "W38",
        "name": "w38_macd",
        "cell": "macd|pct_252|above|95|ret_1|pit_cross_section|none|daily",
        "measure": "macd",
        "transform": "pct_252",
        "direction": "above",
        "threshold": 95.0,
        "horizon": 1,
        "target_note": "ret_1 is the absolute forward return, as registered",
    },
)


def names_from_cache():
    """The 234 names the train row was scored on, taken from the cache header."""
    wide = pd.read_csv(os.path.join(ROOT, CACHE), header=[0, 1], index_col=0, nrows=0)
    return list(wide["roc_12"].columns)


def load_close(names):
    frames = []
    for name in names:
        path = os.path.join(ROOT, PANEL_XS, name + ".csv")
        frame = pd.read_csv(path, usecols=["date", "close"])
        frame["date"] = pd.to_datetime(frame["date"], utc=True)
        frame = frame.set_index("date").astype(float).sort_index()
        frames.append(frame["close"].rename(name))
    return pd.concat(frames, axis=1).sort_index()


def measure_of(close, spec):
    """The library's definition of the three oscillators, one name at a time."""
    out = {}
    for name in close.columns:
        series = close[name].dropna()
        if series.empty:
            out[name] = pd.Series(dtype=float)
            continue
        if spec["measure"] == "tsi":
            built = TSIIndicator(series).tsi()
        elif spec["measure"] == "rsi_14":
            built = RSIIndicator(series, 14).rsi()
        else:
            built = MACD(series).macd()
        out[name] = pd.Series(built.to_numpy(), index=series.index)
    return pd.DataFrame(out).reindex(close.index)


def spans_for(columns):
    from scripts.sweep_xs import panel_spans
    return panel_spans(columns)


def feature(close, spec):
    built = measure_of(close, spec)
    if spec["transform"] == "xs_rank":
        transformed = transform_matrix(built, "xs_rank")
    else:
        transformed = transform_matrix(built, spec["transform"])
    return transformed.shift(1)


def daily_spread(cut, net, spans, spec):
    """Flagged minus the rest, at the registered cut of the lagged feature."""
    masked = apply_listing_mask(cut.reindex(columns=net.columns), spans)
    values = masked.to_numpy(dtype=float)
    returns = net.to_numpy(dtype=float)
    out = np.full(len(values), np.nan)
    for i in range(len(values)):
        both = ~np.isnan(values[i]) & ~np.isnan(returns[i])
        if both.sum() < MIN_NAMES:
            continue
        present = values[i][both]
        if spec["direction"] == "above":
            flagged = present >= spec["threshold"]
        else:
            flagged = present <= spec["threshold"]
        if flagged.sum() < 2 or (~flagged).sum() < 2:
            continue
        got = returns[i][both]
        out[i] = got[flagged].mean() - got[~flagged].mean()
    return pd.Series(out, index=cut.index)


def block(spread, start, end, horizon):
    part = spread[(spread.index >= start) & (spread.index <= end)].dropna()
    if part.empty:
        return {"spread_independent": None, "n_independent": 0, "t": None,
                "n_overlap": 0}
    independent = part.iloc[::horizon]
    t_stat = None
    if len(independent) > 2 and independent.std() > 0:
        t_stat = float(independent.mean() / (independent.std() / np.sqrt(len(independent))))
    return {
        "spread_independent": float(independent.mean()),
        "n_independent": int(len(independent)),
        "t": t_stat,
        "n_overlap": int(len(part)),
    }


def halves(spread, horizon):
    part = spread.dropna()
    if part.empty:
        return {"first": None, "second": None, "n_first": 0, "n_second": 0,
                "same_sign": None}
    mid = len(part) // 2
    first = part.iloc[:mid].iloc[::horizon]
    second = part.iloc[mid:].iloc[::horizon]
    sign = lambda s: 0 if s.empty else (float(s.mean()) > 0) - (float(s.mean()) < 0)
    return {
        "first": None if first.empty else float(first.mean()),
        "second": None if second.empty else float(second.mean()),
        "n_first": int(len(first)),
        "n_second": int(len(second)),
        "same_sign": bool(sign(first) == sign(second) and sign(first) != 0),
    }


def verdict(periods, train_sign):
    held = [periods[name] for name in ("validation", "test")]
    if any(row["n_independent"] < MIN_INDEPENDENT for row in held):
        return "insufficient", "a held-out period holds fewer than 40 independent dates"
    signs = []
    for row in held:
        spread = row["spread_independent"]
        signs.append(0 if spread is None else (spread > 0) - (spread < 0))
    if any(sign != train_sign for sign in signs):
        return "rejected", "a held-out period flips the train sign"
    if any(row["t"] is None or abs(row["t"]) < T_BAR for row in held):
        return "rejected", "a held-out non-overlapping t-stat does not reach 2"
    return "kept", "the spread keeps its sign and the t-stat reaches 2 in both held-out periods"


def lookahead(close, spec):
    """Perturb every close after the midpoint and check the signal there is unchanged.

    A centred window fails this check. The comparison starts at the first
    defined bar, so an empty early stretch cannot make a leak look clean.
    """
    one = close.dropna()
    built = feature(one.to_frame("x"), spec)["x"]
    first = built.reset_index(drop=True).first_valid_index()
    if first is None:
        return False
    first = int(first)
    t = first + (len(one) - first) // 2
    base = built.iloc[first:t + 1].to_numpy(dtype=float)
    other = one.copy()
    other.iloc[t + 1:] = other.iloc[t + 1:] + 1.0
    again = feature(other.to_frame("x"), spec)["x"].iloc[first:t + 1].to_numpy(dtype=float)
    return bool(np.allclose(np.nan_to_num(base), np.nan_to_num(again), atol=1e-8))


def live_correlation(panel, btc_feature):
    """Pearson correlation of the BTC reading with each live heat factor."""
    factors = build_factors(panel)
    aligned = pd.concat(
        [btc_feature.rename("candidate")] + [factors[name] for name in COMPONENTS],
        axis=1).dropna()
    out = {}
    for name in COMPONENTS:
        out[name] = None if aligned.empty else float(aligned["candidate"].corr(aligned[name]))
    return out


def main():
    names = names_from_cache()
    close = load_close(names)
    spans = spans_for(close.columns)
    panel = pd.read_csv(os.path.join(ROOT, PANEL), parse_dates=["date"])
    panel["date"] = pd.to_datetime(panel["date"], utc=True)
    panel = panel.set_index("date").sort_index()
    btc_name = "binance_BTCUSDT" if "binance_BTCUSDT" in close.columns else close.columns[0]
    results = []
    for spec in CELLS:
        cut = feature(close, spec)
        net = close.shift(-spec["horizon"]) / close - 1 - COST
        spread = daily_spread(cut, net, spans, spec)
        periods = {
            name: block(spread, start, end, spec["horizon"])
            for name, start, end in PERIODS
        }
        train_spread = periods["train"]["spread_independent"]
        train_sign = 0 if train_spread is None else (train_spread > 0) - (train_spread < 0)
        word, reason = verdict(periods, train_sign)
        held = lookahead(close[btc_name].dropna(), spec)
        corr = live_correlation(panel, cut[btc_name])
        largest = max(corr, key=lambda k: abs(corr[k] or 0))
        results.append({
            "item": spec["item"],
            "name": spec["name"],
            "cell": spec["cell"],
            "transform": spec["transform"],
            "horizon": spec["horizon"],
            "target_note": spec["target_note"],
            "correlation": corr,
            "largest_abs_correlation": abs(corr[largest] or 0),
            "largest_with": largest,
            "halves": halves(spread, spec["horizon"]),
            "train_sign": train_sign,
            "verdict": word,
            "reason": reason,
            "lookahead_holds": held,
            "periods": periods,
        })
    payload = {
        "prereg_commit": PREREG,
        "prereg": "research/generated.md items 36 to 38",
        "names": int(close.shape[1]),
        "panel_end": str(close.index.max().date()),
        "btc_name": btc_name,
        "cost_note": (
            "thin-tier round trip of 30 bps, no funding carry, matching "
            "scripts/sweep_xs.py net_returns; the panel has no USD open interest"
        ),
        "get_market_positioning_history": "not called",
        "candidates": results,
        "admitted": [row["name"] for row in results if row["verdict"] == "kept"],
    }
    path = write_result(
        "regime-weekly-research", payload,
        inputs=[CACHE, PANEL_XS, PANEL, "research/generated.md"])
    print(path)
    print(json.dumps({
        "names": payload["names"],
        "panel_end": payload["panel_end"],
        "admitted": payload["admitted"],
        "rows": [
            {"name": row["name"], "verdict": row["verdict"],
             "lookahead": row["lookahead_holds"],
             "corr": row["largest_abs_correlation"],
             "periods": row["periods"], "halves": row["halves"]}
            for row in results
        ],
    }, default=str))


if __name__ == "__main__":
    main()
