"""Heat score and the rolling two-year pricing model, written to reports/heat_data.json.

Reads data/panel.csv as regime_tester.panel wrote it and never writes it, so the
panel has one owner. This script used to rebuild the panel and cut it at the last
basis day, which rolled panel.csv back once basis stopped on 2026-11-28; heat has
not used basis since 2026-10-27. Takes no arguments; exit 0 when the file is written.
"""

import json
import os
import sys
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from regime_tester.factors import build_factors
from regime_tester.heat import COMPONENTS, heat_score

PANEL = ROOT / "data" / "panel.csv"
OUT = ROOT / "reports" / "heat_data.json"

HORIZON = 10
WINDOW = 730
MIN_FIT = 400
BAND = 0.4
# a forward return at bar j uses prices through j+HORIZON, so the training
# window for bar i must end at i-HORIZON or it trains on data not yet known
PURGE = HORIZON


def clean_overlap() -> None:
    """Drop a date that appears in both a window file and its continuation."""
    raw = ROOT / "data" / "raw"
    for stem in ("basis_btc_d", "basis_eth_d"):
        path = raw / f"{stem}.json"
        if not path.exists():
            continue
        rows = json.loads(path.read_text())
        dates = [r["date"] for r in rows]
        duplicated = {d for d in dates if dates.count(d) > 1}
        if not duplicated:
            continue
        kept = [r for r in rows if r["date"] not in duplicated]
        write_atomic(path, json.dumps(kept))
        print(f"trimmed {stem}: removed {len(rows) - len(kept)} duplicate dates")


def write_atomic(path: Path, text: str) -> None:
    """tmp, flushed and synced, then renamed: a full disk or a killed step leaves the old file."""
    tmp = path.with_name(f"{path.name}.{os.getpid()}.tmp")
    try:
        with open(tmp, "w") as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, path)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise


def rolling_pricing(scored: pd.DataFrame, factors: pd.DataFrame) -> dict:
    names = [c for c in COMPONENTS if c in factors.columns]
    x = factors[names]
    fwd = scored["btc_price"].shift(-HORIZON) / scored["btc_price"] - 1
    predicted = pd.Series(index=scored.index, dtype=float)
    weights = None
    for i, ts in enumerate(scored.index):
        if i < WINDOW + PURGE:
            continue
        train_x = x.iloc[i - WINDOW - PURGE:i - PURGE]
        train_y = fwd.iloc[i - WINDOW - PURGE:i - PURGE]
        both = pd.concat([train_x, train_y.rename("y")], axis=1).dropna()
        if len(both) < MIN_FIT:
            continue
        matrix = np.column_stack([np.ones(len(both)), both[names].to_numpy()])
        coef, *_ = np.linalg.lstsq(matrix, both["y"].to_numpy(), rcond=None)
        row = x.loc[ts, names]
        if row.isna().any():
            continue
        predicted.loc[ts] = coef[0] + float(np.dot(coef[1:], row.to_numpy()))
        weights = coef
    last = x.iloc[-1]
    intercept = float(weights[0])
    slope_map = {name: float(weights[i + 1]) for i, name in enumerate(names)}
    # dashboard forecast is a line in heat: fit expected return on heat over the
    # same trailing window, so the readout matches the learned model at the
    # current heat level
    heat = scored["heat"]
    tail = pd.concat([heat.rename("h"), fwd.rename("y")], axis=1).dropna().iloc[-(WINDOW + PURGE):-PURGE]
    h = np.column_stack([np.ones(len(tail)), tail["h"].to_numpy()])
    line, *_ = np.linalg.lstsq(h, tail["y"].to_numpy(), rcond=None)
    return {
        "predicted": predicted,
        "learned": [{"name": n, "weight": round(slope_map[n], 4)} for n in names],
        "forecast": {
            "intercept": round(float(line[0]), 5),
            "slope": round(float(line[1]), 5),
            "note": "Expected BTC return over the next 10 days, from a model purged of look-ahead. The ranking does not hold by year: the top-versus-bottom spread was negative in 2022, 2023 and 2026. Treat the number as context, not a forecast.",
        },
        "rank": ranking(predicted, fwd),
    }


def ranking(predicted: pd.Series, fwd: pd.Series) -> str:
    both = pd.concat([predicted.rename("p"), fwd.rename("y")], axis=1).dropna()
    if len(both) < 50:
        return "too few"
    top = both[both["p"] >= both["p"].quantile(0.8)]["y"].mean()
    bot = both[both["p"] <= both["p"].quantile(0.2)]["y"].mean()
    return f"top fifth {top:+.1%}, bottom fifth {bot:+.1%}, n={len(both)}"


def crossings(heat: pd.Series, price: pd.Series, level: float, down: bool) -> list:
    prior = heat.shift(1)
    mask = (prior >= level) & (heat < level) if down else (prior < level) & (heat >= level)
    points = []
    for ts in heat.index[mask.fillna(False)]:
        px = price.loc[ts]
        if pd.notna(px):
            points.append({"t": ts.strftime("%Y-%m-%d"), "p": round(float(px), 2)})
    return points


def main() -> None:
    clean_overlap()
    panel = pd.read_csv(PANEL, index_col=0, parse_dates=True)
    panel.index = pd.to_datetime(panel.index, utc=True)
    # score through the last day the heat inputs exist: BTC price for three
    # legs, ETH funding for the fourth. Basis is not a heat input, so a basis
    # gap no longer moves the cut; the panel file itself is left as it is.
    complete = panel["btc_price"].notna() & panel["eth_funding"].notna()
    panel = panel.loc[: complete[complete].index[-1]]
    print(f"panel {len(panel)} rows, last {panel.index[-1].date()}")

    scored = heat_score(panel)
    factors = build_factors(panel)
    model = rolling_pricing(scored, factors)

    valid = scored.dropna(subset=["heat", "btc_price"])
    dates = [ts.strftime("%Y-%m-%d") for ts in valid.index]
    legs = {}
    for name in COMPONENTS:
        column = f"leg_{name}"
        legs[name] = [None if pd.isna(v) else round(float(v), 4) for v in valid[column]]

    predicted = model["predicted"].reindex(valid.index)
    payload = {
        "dates": dates,
        "price": [round(float(v), 2) for v in valid["btc_price"]],
        "heat": [round(float(v), 4) for v in valid["heat"]],
        "hot": crossings(valid["heat"], valid["btc_price"], BAND, down=False),
        "cold": crossings(valid["heat"], valid["btc_price"], -BAND, down=True),
        "components": [
            {"name": name, "weight": 1, "direction": direction}
            for name, direction in COMPONENTS.items()
        ],
        "legs": legs,
        "forecast": model["forecast"],
        "predicted": [None if pd.isna(v) else round(float(v), 5) for v in predicted],
        "learned_weights": model["learned"],
        "forecast_model": "rolling 2-year regression, refit daily",
    }
    OUT.parent.mkdir(parents=True, exist_ok=True)
    write_atomic(OUT, json.dumps(payload))
    last = valid.index[-1]
    print(f"heat {valid['heat'].iloc[-1]:+.3f} on {last.date()}")
    print(f"forecast line {model['forecast']}")
    print(f"learned {model['learned']}")
    print(f"ranking {model['rank']}")
    print(f"predicted last {predicted.iloc[-1]}")
    print(f"wrote {OUT} bytes {OUT.stat().st_size}")
    # readings the ledger needs
    fwd = panel["btc_price"].shift(-HORIZON) / panel["btc_price"] - 1
    print("ledger_heat", round(float(valid["heat"].iloc[-1]), 4))
    print("ledger_forecast", None if pd.isna(predicted.iloc[-1]) else round(float(predicted.iloc[-1]), 5))
    print("ledger_price", round(float(valid["btc_price"].iloc[-1]), 2))
    ten_back = last - pd.Timedelta(days=HORIZON)
    if ten_back in predicted.index and pd.notna(predicted.loc[ten_back]) and pd.notna(fwd.loc[ten_back]):
        print("prior_date", ten_back.date(), "prior_forecast", round(float(predicted.loc[ten_back]), 5),
              "realized", round(float(fwd.loc[ten_back]), 5))


if __name__ == "__main__":
    main()
