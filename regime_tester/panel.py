"""Combine Coinalyze positioning data with Laevitas basis into one daily panel.

Writes data/panel.csv: one row per day, factors for BTC, ETH, and an alt basket.
The basis is Laevitas futures_annualized_basis at the 90-day tenor, the mean
across the venues that reported that day (rows keyed by exchange name). The
same files also hold rows keyed by tenor ('7', '30', ... '365') for
2026-11-05..11-28: the OI-weighted tenor curve, a different quantity the
retired MCP job saved under the basis stem. Those rows never enter the mean.
scripts/laevitas_refresh.py writes venue rows, those days restated among them,
to data/raw/basis_<asset>_v.json, which wins a day an older file also has.
"""

import json
import os
from pathlib import Path

import pandas as pd

RAW = Path(__file__).resolve().parent.parent / "data" / "raw"
OUT = Path(__file__).resolve().parent.parent / "data" / "panel.csv"
# Exact names, as build_data_json reads them. A glob such as coinalyze_ohlcv*.json
# also took in coinalyze_ohlcv_1h.json (hourly, ends 2026-11-03), which sorts after
# the daily file, so its 00:00 bar overrode the daily close and its extra tokens
# joined the alt basket.
OI_FILE = "coinalyze_open-interest-history.json"
PRICE_FILE = "coinalyze_ohlcv-history.json"
FUNDING_FILE = "coinalyze_funding-rate-history.json"


def load_coinalyze(blob: str, field: str) -> pd.DataFrame:
    frames = []
    for path in sorted(RAW.glob(blob)):
        payload = json.loads(path.read_text())
        inverse = {v: k for k, v in payload["symbols"].items()}
        columns = {}
        for series in payload["data"]:
            # The funding and open-interest files carry series the map does not
            # name (131 of them on 2026-12-14). A KeyError here stops the daily
            # rebuild, so the panel stays at its last good day. The map names
            # the 20 tokens the panel uses; an unnamed series is not one of them.
            token = inverse.get(series["symbol"])
            if token is None:
                continue
            columns[token] = pd.Series(
                {bar["t"]: bar.get(field) for bar in series["history"]}, dtype=float
            )
        frame = pd.DataFrame(columns).sort_index()
        frame.index = pd.to_datetime(frame.index, unit="s", utc=True)
        frames.append(frame)
    if not frames:
        raise FileNotFoundError(blob)
    return pd.concat(frames).groupby(level=0).last().sort_index()


def venue_mean(row: dict) -> float | None:
    """The mean across venues of one basis row, or None when the row is not venue-shaped.

    A venue row's numeric keys are all exchange names (BINANCE, OKX, ...); a venue
    with no value that day is left out. A row with any other numeric key, such as
    the tenor curve's '7' .. '365', is not this quantity and gives None.
    """
    values = {k: v for k, v in row.items()
              if k != "date" and isinstance(v, (int, float)) and not isinstance(v, bool)}
    if not values or not all(str(k).isalpha() for k in values):
        return None
    return sum(values.values()) / len(values)


def basis_files(raw: Path, token: str) -> list:
    """Every basis_<token>*.json, with laevitas_refresh's basis_<token>_v.json last.

    The loader keeps the last row it reads for a date, so the producer's row wins
    a day an older file also has.
    """
    return sorted(raw.glob(f"basis_{token.lower()}*.json"), key=lambda p: (p.stem.endswith("_v"), p.name))


def load_basis(token: str) -> pd.Series:
    rows = []
    for path in basis_files(RAW, token):
        rows.extend(json.loads(path.read_text()))
    by_date = {}
    for row in rows:
        value = venue_mean(row)
        if value is not None:
            by_date[row["date"]] = value
    series = pd.Series(by_date, dtype=float).sort_index()
    series.index = pd.to_datetime(series.index, unit="ms", utc=True)
    return series.rename(f"basis_{token.lower()}")


def load_inputs() -> dict:
    """The three Coinalyze frames build() combines, read once."""
    return {
        "oi": load_coinalyze(OI_FILE, "c"),
        "price": load_coinalyze(PRICE_FILE, "c"),
        "funding": load_coinalyze(FUNDING_FILE, "c"),
    }


def input_ends(inputs: dict) -> dict:
    """Last bar of BTC price, funding and OI, so a stale panel names the input that lags."""
    def end(frame):
        last = frame["BTC"].last_valid_index() if "BTC" in frame else None
        return None if last is None else last.date().isoformat()

    return {"btc_price": end(inputs["price"]), "btc_funding": end(inputs["funding"]), "btc_oi": end(inputs["oi"])}


def build(inputs=None) -> pd.DataFrame:
    inputs = inputs or load_inputs()
    oi, price, funding = inputs["oi"], inputs["price"], inputs["funding"]

    total_oi = oi.sum(axis=1)
    alt_oi = oi.drop(columns="BTC").sum(axis=1)
    spread = ((alt_oi - oi["BTC"]) / total_oi).rename("oi_spread")

    # OI-weighted funding across the alt basket. BTC and ETH funding are perps.
    # An alt with OI but no funding that day leaves the weights as well as the
    # sum, and a day with no alt funding at all is a gap, not 0.
    alt_weights = oi.drop(columns=["BTC", "ETH"])
    alt_fund = funding.drop(columns=["BTC", "ETH"]).reindex(index=alt_weights.index, columns=alt_weights.columns)
    paired = alt_weights.where(alt_fund.notna())
    weighted = (alt_fund * paired).sum(axis=1, min_count=1) / paired.sum(axis=1, min_count=1)
    alt_funding = weighted.rename("alt_funding")

    btc_share = (oi["BTC"] / total_oi).rename("btc_oi_share")

    panel = pd.concat([
        price["BTC"].rename("btc_price"),
        price["ETH"].rename("eth_price"),
        funding["BTC"].rename("btc_funding"),
        funding["ETH"].rename("eth_funding"),
        alt_funding,
        spread,
        btc_share,
        load_basis("BTC"),
        load_basis("ETH"),
    ], axis=1).sort_index()

    # equal-weight alt basket price, for scoring the regime against the market.
    # fill_method=None, stated rather than left to the pandas version: a missing
    # close is not carried forward, so an alt drops out of the mean on a missing
    # day and the day after, and for good once its series ends, instead of
    # counting as 0%. That is pandas 3's only rule; pandas 2 padded by default.
    alt_prices = price.drop(columns=["BTC", "ETH"])
    panel["alt_price"] = (1 + alt_prices.pct_change(fill_method=None).mean(axis=1).fillna(0)).cumprod()

    # dispersion: how far apart the alts are moving. High dispersion preceded
    # stronger alt returns in both halves and is only moderately tied to momentum.
    panel["dispersion_14"] = alt_prices.pct_change(14, fill_method=None).std(axis=1)
    # only rows where price and funding are both present; a partial day is not a day
    panel = panel.dropna(subset=["btc_price", "btc_funding"])
    return drop_partial_tail(panel, {"oi": oi, "alt_price": alt_prices, "alt_funding": alt_fund})


def drop_partial_tail(panel: pd.DataFrame, coverage: dict, share: float = 0.8, lookback: int = 8) -> pd.DataFrame:
    """Drop trailing days whose alt coverage collapsed: a refresh that landed BTC and ETH but not yet the alts.

    scripts/refresh_coinalyze.py saves BTC and ETH first and the alts in later chunks, so a run cut short can leave
    the newest day with BTC price and funding (the row gate above) and few or no alts. Kept, that day would book the
    alt basket at 0%, and oi_spread and btc_oi_share over BTC and ETH alone: values nobody observed. A trailing day
    is dropped while any input's count of names with data falls below `share` of its median over the `lookback`
    days before it. Only the tail is touched, so history never changes; the panel simply ends at the last complete
    day, its age shows the lag, and the next refresh brings the day back.
    """
    counts = {name: frame.notna().sum(axis=1).reindex(panel.index, fill_value=0) for name, frame in coverage.items()}
    end = len(panel)
    while end > lookback:
        at = panel.index[end - 1]
        partial = False
        for count in counts.values():
            usual = count.iloc[end - 1 - lookback:end - 1].median()
            if pd.notna(usual) and usual > 0 and count.loc[at] < share * usual:
                partial = True
        if not partial:
            break
        end -= 1
    return panel.iloc[:end]


def main(today=None) -> None:
    """Write data/panel.csv (tmp, synced, renamed), then exit 1 with STALE when it ends over two days ago."""
    from datetime import datetime, timezone
    inputs = load_inputs()
    panel = build(inputs)
    tmp = OUT.with_name(f"{OUT.name}.{os.getpid()}.tmp")  # per process, so two builds cannot share one tmp
    try:
        with open(tmp, "w", newline="") as handle:
            panel.to_csv(handle)
            handle.flush()
            os.fsync(handle.fileno())
        tmp.replace(OUT)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise
    today = today or datetime.now(timezone.utc).date()
    last = panel.dropna(subset=["btc_price"]).index.max().date()
    age = (today - last).days
    # recover keeps the last lines of the output, so both lines name every input's end
    ends = ", ".join(f"{name} {day}" for name, day in input_ends(inputs).items())
    print(f"today {today}  panel ends {last}  age {age} days  inputs end: {ends}")
    if age > 2:
        raise SystemExit(f"STALE: panel is {age} days behind ({ends})")


if __name__ == "__main__":
    main()
