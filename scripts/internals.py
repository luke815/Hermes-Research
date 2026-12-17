"""Market internals from the point-in-time panel. Breadth, funding, open interest.

Reads the binance_*.csv files of data/panel_xs/ and writes the internals key of
dashboard/data.json. A name with no history is absent, not filled. Percentiles
are against the trailing year of the same series.

Only Binance files are read: the stopped Bybit and OKX history files would
count as names with no close on every recent day. A breadth share is taken over
the names that have a close and a full window on that date; a name with no
close, or under 50 (200, 30) days of history, drops out of the denominator
instead of counting as "not above"; breadth_names gives each denominator on
the as_of. The rows are calendar days, so a window of 50 rows is 50 days even
across an outage no file has rows for. The as_of day is the newest date whose
close count is at least 0.8 times the median count of the 8 dates before it
that some file has (the rule in alt_ls_board.py main, taken before the
calendar reindex), so a partial refresh on the newest day is not read as the
market. A percentile is reported only when the as_of day has the reading.

A collapsed breadth is not published. When fewer than THIN_SHARE (half) of the names with a close on the as_of
have a full 50-day window, as after a day every file lacks (the 2026-11-23 and 11-29..12-05 panel_xs holes left 0
of 873), the script prints one line starting THIN-BREADTH with the numbers and exits 3 without writing, so recover
shows a FAIL and the last key stays rather than a run of nulls.

Usage: python3 scripts/internals.py
Exit 0 when the key is written; 3 when there is no panel, no complete day or a thin breadth, and nothing is written.
"""

import os
import sys

import pandas as pd

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from dashboard_io import write_key  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PANEL = os.path.join(ROOT, "data", "panel_xs")
KEY = os.path.join(ROOT, "dashboard", "keys", "internals.json")


def load():
    frames = []
    if not os.path.isdir(PANEL):
        return pd.DataFrame()
    for name in sorted(os.listdir(PANEL)):
        if not (name.startswith("binance_") and name.endswith(".csv")):
            continue
        frame = pd.read_csv(os.path.join(PANEL, name), usecols=lambda c: c in
                            ("date", "close", "funding_rate", "oi_usd"))
        if "date" not in frame.columns or "close" not in frame.columns or frame["close"].notna().sum() < 60:
            continue
        frame["date"] = frame["date"].astype(str).str.slice(0, 10)
        frame["name"] = name.replace(".csv", "")
        frames.append(frame)
    return pd.concat(frames, ignore_index=True) if frames else pd.DataFrame()


YEAR = 365  # crypto trades every day; 252 bars is eight months, not a year
THIN_SHARE = 0.5  # below this share of universe_n with a full 50-day window, the breadth is not published


def pct_of_year(series):
    """The as_of value's rank in the trailing year (the last YEAR calendar days), or None when the as_of has none.

    The series ends on the as_of day. When its value there is null (no name has a full window), an older day's
    rank is not reported under the as_of.
    """
    if series.empty or pd.isna(series.iloc[-1]):
        return None
    year = series.iloc[-YEAR:].dropna()
    return float((year <= year.iloc[-1]).mean())


def share(hit, valid):
    """The share of names where hit holds, over the names valid on that date; a date with none is null."""
    return hit.astype(float).where(valid).mean(axis=1)


def last_complete(wide):
    """The newest date whose close count is at least 0.8 times the median count of the 8 days before it, or None.

    wide has a row only for the dates some file has, as alt_ls_board's closes do. A calendar day no file has is
    not a count of 0 here: eight such days would make the median 0 and pass a partial newest day.
    """
    count = wide.notna().sum(axis=1)
    full = count[count >= 0.8 * count.rolling(8).median().shift(1)]
    return full.index[-1] if len(full) else None


def build():
    """The internals key from the panel files. Exits 3, nothing written, when there is no panel or no complete day."""
    stacked = load()
    if stacked.empty:
        print("no panel: no binance_*.csv file in data/panel_xs with 60 closes; nothing written")
        sys.exit(3)
    wide = stacked.pivot_table(index="date", columns="name", values="close")
    wide = wide.sort_index()
    # the completeness rule on the dates the files have, before the calendar reindex below
    last = last_complete(wide)
    if last is None:
        print("no complete day: no date has 0.8 times the trailing 8-day median count of closes; nothing written")
        sys.exit(3)
    if last != wide.index[-1]:
        print(f"newest day {wide.index[-1]} has {int(wide.iloc[-1].notna().sum())} closes; as_of is {last}")
    # calendar days: a day no file has is a row of nulls, so a rolling window counts days, not rows
    days = pd.date_range(wide.index[0], last, freq="D").strftime("%Y-%m-%d")
    wide = wide.reindex(days)
    ma50 = wide.rolling(50, min_periods=50).mean()
    ma200 = wide.rolling(200, min_periods=200).mean()
    high30 = wide.rolling(30, min_periods=30).max()
    low30 = wide.rolling(30, min_periods=30).min()
    valid_50, valid_200 = wide.notna() & ma50.notna(), wide.notna() & ma200.notna()
    valid_30 = wide.notna() & high30.notna()
    above_50 = share(wide.gt(ma50), valid_50)
    above_200 = share(wide.gt(ma200), valid_200)
    at_high = share(wide.eq(high30), valid_30)
    at_low = share(wide.eq(low30), valid_30)
    highs_minus_lows = at_high - at_low
    funding = stacked.pivot_table(index="date", columns="name", values="funding_rate") \
        if "funding_rate" in stacked.columns else pd.DataFrame()
    oi = stacked.pivot_table(index="date", columns="name", values="oi_usd") \
        if "oi_usd" in stacked.columns else pd.DataFrame()
    fund_last = funding.loc[last].dropna() if last in funding.index else pd.Series(dtype=float)
    oi_last = oi.loc[last].dropna() if last in oi.index else pd.Series(dtype=float)

    def at_last(series):
        value = series.loc[last]
        return round(float(value), 4) if pd.notna(value) else None

    internals = {
        "as_of": str(last),
        "universe_n": int(wide.loc[last].notna().sum()),
        # each breadth share's denominator on the as_of: the names with a close and a full window, which can be
        # far fewer than universe_n after a day the files lack (N11 posts these beside universe_n)
        "breadth_names": {"above_50d": int(valid_50.loc[last].sum()), "above_200d": int(valid_200.loc[last].sum()),
                          "new_highs_minus_lows": int(valid_30.loc[last].sum())},
        "breadth": {
            "above_50d": at_last(above_50),
            "above_200d": at_last(above_200),
            "new_highs_minus_lows": at_last(highs_minus_lows),
        },
        "funding": {
            "median": round(float(fund_last.median()), 6) if len(fund_last) else None,
            "unit": "fraction per day (daily sum of settlements, A1)",
            "share_negative": round(float((fund_last < 0).mean()), 4) if len(fund_last) else None,
        },
        "oi": {"total_usd": round(float(oi_last.sum()), 0) if len(oi_last) else None},
        "pct_1y": {
            "above_50d": pct_of_year(above_50),
            "above_200d": pct_of_year(above_200),
            "new_highs_minus_lows": pct_of_year(highs_minus_lows),
        },
        "series": {
            "date": list(wide.index[-YEAR:]),
            "above_50d": [None if pd.isna(v) else round(float(v), 4) for v in above_50.iloc[-YEAR:]],
            "above_200d": [None if pd.isna(v) else round(float(v), 4) for v in above_200.iloc[-YEAR:]],
        },
    }
    return internals


def thin_breadth(internals):
    """The THIN-BREADTH line when under THIN_SHARE of the as_of's names have a full 50-day window, else None."""
    names, universe = internals["breadth_names"]["above_50d"], internals["universe_n"]
    if names >= THIN_SHARE * universe:
        return None
    return (f"THIN-BREADTH as_of {internals['as_of']}: above_50d has {names} names with a full 50-day window of "
            f"{universe} with a close (under {THIN_SHARE:g} of them); breadth not published, nothing written")


def main():
    internals = build()
    thin = thin_breadth(internals)
    if thin:
        print(thin)
        sys.exit(3)
    write_key(KEY, internals)
    print(f"internals as_of {internals['as_of']} names {internals['universe_n']} "
          f"above_50d {internals['breadth']['above_50d']}")


if __name__ == "__main__":
    main()
