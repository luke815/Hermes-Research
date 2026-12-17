"""Rules of data/panel_xs_long, the long daily store, shared by its puller and its integrity check.

The store holds every USDT perp Binance ever listed, one file per contract life, from its first day. data/panel_xs
cannot serve a study of 2019 to 2022: its live names start around 2022-10-06, the reach of one 1,500-bar call, while
names that stopped before then are whole, so its early years hold the dead without the survivors.

One life, one file. A symbol is not a contract: BNXUSDT has bars from April 2022, while the contract under that name was
listed on 2023-02-22 at 1.41, a new price unit; TLMUSDT, CVCUSDT, CTKUSDT and others were settled and listed again
months later. Days are joined into one series only while the contract went on trading, so no return in a file spans a
settlement:
  - SPLIT_DAYS or more days without a trade (no bar, or a flat zero-volume bar) end a life;
  - so does a shorter stop, or none, when the next day's whole range is PRICE_BREAK times away from the last close.
    A contract that trades through midnight opens where it closed, so its last close lies in or near the next range;
    a new price unit (a redenomination) or a new coin does not.
The first life keeps the symbol's name and the later ones are <SYMBOL>__life2 and so on, so a file never changes what
it means when the symbol is listed again.

The exchange describes one contract per symbol, the newest, so its listing date, type and status go only to the lives
that contract had (contract_of). Binance gives dead coins' tickers to stocks: MDTUSDT is an EQUITY perp since
2026-10-21 and was a coin before, and a dead coin with the stock's type would be missing from every crypto study. The
listing date may also lie in an earlier life: ICPUSDT has 2021-07-30, stopped on 2022-06-10 and went on on 2022-09-27.

A renamed coin is two contracts (MATICUSDT settled, POLUSDT listed) and they are not joined: a position did not carry
over. RENAMES names the known pairs, so a study can tell a rename from a death, and each is checked against the two
prices before it is called a link. A contract on 1,000 coins (1000SHIBUSDT) is kept in its own unit, with the
multiplier beside it; returns and USD volume do not depend on it.

Nothing here reads the network or writes.
"""

from __future__ import annotations

import csv
import os
import re
from datetime import date, timedelta

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
STORE = os.path.join(ROOT, "data", "panel_xs_long")
# the first nine are data/panel_xs's columns in its units: funding_rate is the sum of the UTC day's settlements, a
# fraction per day. partial is 1 on the first and the last day of a life, which are not whole days. source: m monthly
# archive file, d daily archive file (both with Binance's checksum), a Binance's API
COLUMNS = ("date", "close", "high", "low", "volume_base", "volume_usd", "funding_rate", "funding_count",
           "funding_interval_hours", "partial", "source")
# kind, status and the two dates are the exchange's for the life's own contract, blank or unknown when it no longer lists
# that one. gap_absent: of the days between the life before and this one, those the sources have no bar for at all
INDEX_FIELDS = ("id", "file", "state", "reason", "symbol", "life", "lives", "starts_by", "gap_absent", "base", "multiplier",
                "kind", "crypto", "status", "alive", "onboard_date", "settle_date", "first_day", "last_day", "rows", "holes",
                "hole_days", "flat_days", "funded_days", "funding_missing", "restated", "source_m", "source_d", "source_a",
                "overlap_days", "overlap_differ", "overlap_worst", "funding_overlap", "funding_differ", "sha256",
                "built_at")
SPLIT_DAYS = 7
PRICE_BREAK = 2.0
TRADFI_FROM = "2025-12-11"  # the first perp on a stock or metal in exchangeInfo on 2026-12-17 (XAUUSDT)
# Perps on an index of coins, by the names in data/binance_symbols.txt. exchangeInfo types them INDEX while it lists them;
# a settled one has no type left. universe_rank's list lacks three of them, and the boards read that list too, so adding
# them there could move past weeks
INDEX_BASKETS = ("BLUEBIRDUSDT", "BTCDOMUSDT", "DEFIUSDT", "FOOTBALLUSDT")
MULTIPLIER = re.compile(r"^(1000000|10000|1000|1M)(?=[^\d])(.+)$")
# (old symbol, new symbol, price of the new contract over the old one's). Written from memory of Binance's notices on
# 2026-12-17, so a pair counts only once the store's own closes confirm the ratio (link_of)
RENAMES = (
    ("LENDUSDT", "AAVEUSDT", 100.0), ("BTTUSDT", "1000BTTCUSDT", 1.0), ("COCOSUSDT", "COMBOUSDT", 1.0),
    ("TOMOUSDT", "VICUSDT", 1.0), ("RNDRUSDT", "RENDERUSDT", 1.0), ("GALUSDT", "GUSDT", 1 / 60),
    ("MATICUSDT", "POLUSDT", 1.0), ("KLAYUSDT", "KAIAUSDT", 1.0), ("FTMUSDT", "SUSDT", 1.0),
    ("BNXUSDT", "FORMUSDT", 1.0), ("EOSUSDT", "AUSDT", 1.0), ("MKRUSDT", "SKYUSDT", 1 / 24000),
    ("OMNIUSDT", "NOMUSDT", 1 / 75), ("DODOUSDT", "DODOXUSDT", 1.0),
)


def shift(day, days):
    return (date.fromisoformat(day) + timedelta(days=days)).isoformat()


def days_between(first, last):
    """Whole days from first to last; 1 for neighbours."""
    return (date.fromisoformat(last) - date.fromisoformat(first)).days


def split_symbol(symbol):
    """(coin, multiplier): 1000SHIBUSDT is ('SHIB', 1000), BTCUSDT is ('BTC', 1), 1INCHUSDT is ('1INCH', 1)."""
    stem = symbol[:-4] if symbol.endswith("USDT") and len(symbol) > 4 else symbol
    got = MULTIPLIER.match(stem)
    if not got:
        return stem, 1
    return got.group(2), 1_000_000 if got.group(1) == "1M" else int(got.group(1))


def price_gap(close, low, high):
    """How many times the last close lies outside the next day's range; 1.0 when it is inside it."""
    if not (close > 0 and low > 0 and high > 0):
        return float("inf")
    return max(low / close, close / high, 1.0)


def lives(rows, alive=False):
    """The contract lives in one symbol's daily rows (dicts in date order): [{rows, starts_by, absent}].

    A life starts on its first traded day and ends on its last one: the flat bars Binance prints after a settlement
    belong to no life. Untraded days inside a life stay, as the source has them. alive: the symbol trades now, so days
    without volume at the very end stay with the last life. absent: the days before a later life with no bar at all.
    """
    out, start, prev, why, unseen = [], None, None, "listing", 0
    for i, row in enumerate(rows):
        if not row["volume_base"] > 0:
            continue
        if prev is None:
            start = i
        else:
            idle = days_between(rows[prev]["date"], row["date"]) - 1
            absent = idle - (i - prev - 1)  # untraded days the source has no bar for at all
            away = price_gap(rows[prev]["close"], row["low"], row["high"])
            if idle >= SPLIT_DAYS or away >= PRICE_BREAK:
                out.append({"rows": rows[start:prev + 1], "starts_by": why, "absent": unseen})
                start, unseen = i, absent
                why = (f"{idle} days without a trade, {absent} of them without a bar" if idle >= SPLIT_DAYS
                       else f"price {away:.1f} times away")
        prev = i
    if prev is not None:
        tail = rows[start:] if alive else rows[start:prev + 1]
        out.append({"rows": tail, "starts_by": why, "absent": unseen})
    return out


def contract_of(seen, first, last):
    """The exchange's row for the contract that traded from first to last, or {} when it no longer lists that one.

    seen is the symbol's census row: the newest contract, with the ones the census saw before it under "earlier". A
    contract cannot have traded before it was listed, so a life that began before the listing day and was over by that
    day is another contract's. One that began earlier and went on is this one's (bars a little before the stated day).
    """
    for row in (seen, *reversed(seen.get("earlier", ()))):
        listed = row.get("onboard_date")
        if not listed or listed <= first or listed < last:
            return row
    return {}


def coin_type(row):
    """Whether the exchange's row says the contract is on a coin, or says nothing."""
    return row.get("contract_type") in (None, "", "PERPETUAL") and row.get("underlying_type") in (None, "", "COIN")


def is_coin(symbol, seen, contract, last, is_crypto):
    """Whether a contract that ended on last belongs in a crypto study: the exchange's own type where it gives one, and
    universe_rank's list (is_crypto), which also leaves out gold tokens.

    seen is the symbol's census row, contract the one of them contract_of gave. The list is of today's tickers, so it is
    not asked about a coin whose ticker a stock has now, nor about a contract that ended before the first stock perp.
    """
    if symbol == "BTCUSDT":  # the list leaves it out as the benchmark
        return True
    if symbol in INDEX_BASKETS or not coin_type(contract):
        return False
    stock_since = not coin_type(seen) if contract.get("contract_type") else last < TRADFI_FROM
    return stock_since or is_crypto(symbol[:-4])


def life_id(symbol, life):
    return symbol if life == 1 else f"{symbol}__life{life}"


def file_name(contract):
    return f"binance_{contract}.csv"


def missing_runs(days, first=None, last=None):
    """The runs (first, last) of calendar days not in days, from first to last (default: its own ends)."""
    have = set(days)
    if not have and (first is None or last is None):
        return []
    day, end, runs, start = first or min(have), last or max(have), [], None
    while day <= end:
        if day not in have:
            start = start or day
        elif start:
            runs.append((start, shift(day, -1)))
            start = None
        day = shift(day, 1)
    if start:
        runs.append((start, end))
    return runs


def read_index(store=None):
    """The index rows as dicts of strings, or [] when there is no index."""
    path = os.path.join(store or STORE, "index.csv")
    if not os.path.exists(path):
        return []
    with open(path, newline="", encoding="utf-8") as handle:
        return list(csv.DictReader(handle))


def read_life(row, store=None):
    """One index row's file as a pandas frame, dates as YYYY-MM-DD strings."""
    import pandas as pd
    return pd.read_csv(os.path.join(store or STORE, row["file"]), dtype={"date": str, "source": str})


def link_of(old_rows, new_rows, ratio, days=30, within=0.15):
    """Whether two contracts' closes carry the stated rename ratio: (confirmed, measured ratio or None).

    Compares the old contract's last close with the new one's first close after it, at most days apart.
    """
    if not len(old_rows) or not len(new_rows):
        return False, None
    last_day, last_close = old_rows[-1]
    after = [(day, close) for day, close in new_rows if day >= last_day]
    if not after or days_between(last_day, after[0][0]) > days or not last_close > 0:
        return False, None
    measured = after[0][1] / last_close
    return abs(measured / ratio - 1) <= within, measured
