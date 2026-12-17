"""The long/short book's rules and accounting, shared by the LS2 study and the paper desk. Neither copies any of it.

The rules are research/outside/LS2_PREREG.md, and "§" below means its sections. numpy and pandas only: this file writes
nothing, asks no vendor and holds no state, so the same Bars give the same answer on every call.

Dates. Everything is a UTC calendar day, and a bar is dated by the day it opens on and closes at 24:00 UTC of that day.
t is the signal Monday, e = t+1 the entry close and x = t+8 the exit close (§3). A function that takes t reads nothing
dated after t. Dates may be given as strings, dates or Timestamps.

Units.
  price, volume    USDT; volume_usd is one day's
  funding          a fraction per day (0.0003 is 3 bps), the sum of the day's settlements; positive: longs pay
  returns          fractions
  w, h             signed notional at the entry close over one full side: 0.05 is 5% of a side, negative is short.
                   Money results are linear in them, so weights in percent of a book give results in percent of it
  mark, week       signed results, gains positive: funding paid and charges are negative. Add them up
  trade_cost       a cost, positive. Subtract it

Contracts. A column of Bars is one contract life under its long-store id: BNXUSDT, then BNXUSDT__life2 after a
settlement and relisting (regime_tester/panel_long.py). contract() finds the column behind a name like RIVER.

Bars are read, never edited: to test a change, build a changed copy with dataclasses.replace.
"""

from __future__ import annotations

import csv
import importlib
import json
import os
import sys
from dataclasses import dataclass, field
from datetime import datetime

import numpy as np
import pandas as pd

from regime_tester import panel_long as pl
from regime_tester.panel_integrity import read_panel_csv, today_utc

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
END = "2026-11-30"  # the last day taken from data/panel_xs_long; data/panel_xs after it (§2)

MIN_NAMES, FRACTION, BAND, NAME_CAP = 40, 0.20, 1.5, 0.125
RATE_LIQUID, RATE_THIN, LIQUID_ADV, RATE_BTC = 0.0015, 0.0030, 100e6, 0.0006  # each way
SETTLE_DAYS, SETTLE_CHARGE, MIN_ADV = 3, 0.05, 15e6
EQUAL_CAP = 1.5  # no name above 1.5 times an equal share of its side (§8)
MIN_AGE = 120  # days since the first traded day
WINDOW, MIN_RETURNS, CLIP = 90, 80, 0.30  # days of the risk estimates, returns needed in them, clip of a daily return
ADV_DAYS, ADV_TRADED = 30, 28
WEEK, MIN_FUNDED = 7, 6
JUMP = 4.0  # a one-day move above this many times, or below one over it, is listed
GRACE_HOURS = 6  # after a close: how long a price or a funding that is not on file is waited for in any case
USUAL_DAYS, READY_SHARE = 28, 0.98  # a day is on file when this share of the most contracts of any of these days has its bar
DONE_SHARE = 0.50  # the same once the daily append says it is done: only a panel that has lost files is below this
MAKE_DO_HOUR, MAKE_DO_SHARE = 16, 0.80  # on a Tuesday (UTC): from then on a list is made on what there is, if it is this much
BTC = "BTC"  # the hedge's row in what mark, week and trade_cost return; no column has this name
COLUMNS = ("close", "high", "low", "volume_usd", "funding_rate")


@dataclass(frozen=True)
class Bars:
    """Daily bars of the coins §4 rule 1 lets in. Every frame is date x contract on one daily calendar without a gap,
    NaN where the source has nothing; a missing value is never a zero."""

    close: pd.DataFrame
    high: pd.DataFrame
    low: pd.DataFrame
    volume_usd: pd.DataFrame
    funding: pd.DataFrame  # fraction per day
    btc_close: pd.Series
    btc_funding: pd.Series  # fraction per day
    unknown_class: list = field(default_factory=list)  # symbols without a Binance underlyingType on file, kept as coins
    jumps: list = field(default_factory=list)  # (contract, YYYY-MM-DD, close over the day before's) beyond JUMP, all kept
    left_out: dict = field(default_factory=dict)  # {symbol: reason}: contracts that should be here and are not
    # contracts the long store has trading after END and data/panel_xs has no bar of after it: they read as settled
    no_tail: list = field(default_factory=list)
    kept: list = field(default_factory=list)  # symbols that are here only because load() was told to keep them

    def __post_init__(self):
        index, columns = self.close.index, self.close.columns
        if not isinstance(index, pd.DatetimeIndex) or index.tz is not None or not len(index):
            raise ValueError("Bars need a calendar of UTC days without a time zone")
        if (np.diff(_days_of(index)) != 1).any():
            raise ValueError("the Bars calendar skips or repeats a day")
        if not columns.is_unique or BTC in columns:
            raise ValueError(f"a contract twice in Bars, or one called {BTC}")
        for frame in (self.high, self.low, self.volume_usd, self.funding):
            if not (frame.index.equals(index) and frame.columns.equals(columns)):
                raise ValueError("the frames of Bars do not share their days and contracts")
        if not (self.btc_close.index.equals(index) and self.btc_funding.index.equals(index)):
            raise ValueError("the BTC series of Bars do not share the frames' days")


def _days_of(index):
    return np.asarray(index.values, dtype="datetime64[D]").astype(np.int64)


# ---------------------------------------------------------------- reading the files
def load(root, classes, history=True, today=None, keep=()):
    """Bars from the files under root (the repository).

    root     data/panel_xs_long through END, then data/panel_xs's binance_* files; data/binance_listings.csv for types
    classes  research/outside/ls2_classes.json, parsed:
               {"exclude":  {name without USDT: reason}   BTC, ETH, stablecoins, index contracts, metals
                "left_out": {symbol with USDT: reason}}   contracts check_panel_long refuses, left out by name (§13 G0)
    history  False reads data/panel_xs alone, for every date. The desk can run so while the long store is being built;
             most live names start 2022-10 there, so ages are short and no study may use it
    today    bars of this day (YYYY-MM-DD, default the UTC day) and after are dropped: today's is still open
    keep     contracts loaded from data/panel_xs whatever their class and the classes list say now, for a book that holds them
             since before that changed. new_list_bars() takes them out again

    history=True raises check_panel_long.BadStore, with the reasons, while the store is not fit to use or does not reach
    END. ValueError: a file of another venue, no BTC, or a classes list that is not one. data/panel_xs also holds Bybit
    and OKX files: they are never opened.
    """
    today = today or today_utc()
    exclude, refused = _classes(classes)
    types = _types(root)
    store, panel = os.path.join(root, "data", "panel_xs_long"), _panel_files(os.path.join(root, "data", "panel_xs"))
    stored = _store_rows(store, refused, today) if history else {}
    out_of_class = _script("universe_rank").NOT_CRYPTO | exclude
    parts, unknown, left_out, no_tail, kept = {}, [], {}, [], []
    keep = {str(contract).split("__life")[0] for contract in keep} & set(panel)
    for symbol in sorted(set(stored) | set(panel) | set(refused)):
        kind = types.get(symbol, "")
        outside = symbol != "BTCUSDT" and (kind not in ("", "COIN") or symbol[:-len("USDT")] in out_of_class)
        if symbol in keep and (outside or symbol in refused):
            kept.append(symbol)
        elif outside:
            continue  # §4 rule 1. BTC is read for the hedge and leaves the columns in _frames
        elif symbol in refused and symbol not in stored:
            left_out[symbol] = refused[symbol]
            continue
        frame = read_bars(panel[symbol], today) if symbol in panel else None
        if not history:
            made = _join(symbol, [], store, frame)
        else:
            early = frame[(frame["date"] <= END) & (frame["volume_base"] > 0)] if frame is not None else ()
            if symbol not in stored and len(early):
                left_out[symbol] = f"traded in data/panel_xs on {early['date'].iloc[0]}, and the long store does not have it"
                continue
            rows = [row for row in stored.get(symbol, ()) if row["first_day"] <= END]
            made = _join(symbol, rows, store, frame[frame["date"] > END] if frame is not None else None)
            if rows and rows[-1]["last_day"] > END and len(made[rows[-1]["id"]]) == 1:
                no_tail.append(rows[-1]["id"])
        parts.update(made)
        if made and not kind and symbol != "BTCUSDT":
            unknown.append(symbol)
    return _frames(parts, unknown, left_out, no_tail, kept)


def new_list_bars(bars):
    """The bars without the contracts that load() only kept for a book that holds them: who a new list may have."""
    if not bars.kept:
        return bars
    gone = [c for c in bars.close.columns if c.split("__life")[0] in set(bars.kept)]
    frames = (frame.drop(columns=gone) for frame in (bars.close, bars.high, bars.low, bars.volume_usd, bars.funding))
    return Bars(*frames, bars.btc_close, bars.btc_funding, unknown_class=bars.unknown_class, jumps=bars.jumps,
                left_out=bars.left_out, no_tail=bars.no_tail)


def _store_rows(store, refused, today):
    """{symbol: its index rows, one per life in order} of the long store, or BadStore when it is not fit to use."""
    check = _script("check_panel_long")
    good = check.require(store=store, allow=tuple(refused), now=datetime.fromisoformat(today))
    if good["through"] < END:
        raise check.BadStore([f"the last finished round ends {good['through']}, before {END}"])
    out = {}
    for row in good["rows"]:
        _binance(row["file"])
        out.setdefault(row["symbol"], []).append(row)
    return out


def _join(symbol, rows, store, frame):
    """{contract: [frames of days]} of one symbol: its long-store lives cut at END, then the data/panel_xs days in frame.

    Those days go on with the last life, or start a new one, by panel_long's rules. A day without high and low is judged
    by its close alone.
    """
    out, number, seed = {}, 0, None
    for row in rows:
        days = pl.read_life(row, store)
        out[row["id"]] = [days[days["date"] <= END]]
        number, seed = int(row["life"]), out[row["id"]][0]
    if frame is None or not len(frame):
        return out
    fields = ["date", "close", "high", "low", "volume_base"]
    days = frame[fields].assign(high=frame["high"].fillna(frame["close"]), low=frame["low"].fillna(frame["close"]))
    if seed is not None:
        days = pd.concat([seed.loc[seed["volume_base"] > 0, fields].iloc[[-1]], days], ignore_index=True)
    for offset, life in enumerate(pl.lives(days.to_dict("records"))):
        first, last = life["rows"][0]["date"], life["rows"][-1]["date"]
        part = frame[(frame["date"] >= first) & (frame["date"] <= last)]
        if seed is not None and offset == 0:
            out[rows[-1]["id"]] += [part] if len(part) else []
        else:
            number += 1
            out[pl.life_id(symbol, number)] = [part]
    return out


def read_bars(path, today=None):
    """One data/panel_xs file as a frame of date (YYYY-MM-DD), COLUMNS and volume_base. A day without a price is dropped.

    A file of another venue raises ValueError: the study prices, funds and trades Binance contracts only (§2).
    """
    _binance(path)
    frame = read_panel_csv(path, today=today)
    if "date" not in frame.columns or "close" not in frame.columns:
        return pd.DataFrame(columns=["date", *COLUMNS, "volume_base"])
    frame = frame.reindex(columns=["date", *COLUMNS, "volume_base"])
    frame = frame[frame["close"] > 0].reset_index(drop=True)
    return frame.assign(volume_base=frame["volume_base"].fillna(frame["volume_usd"]).astype(float))


def _binance(path):
    name = os.path.basename(str(path))
    if not name.startswith("binance_"):
        raise ValueError(f"{name} is not a Binance file: LS2 and the desk read Binance contracts only")


def _script(name):
    """A module of scripts/, imported when load needs it: everything else here runs without them."""
    scripts = os.path.join(ROOT, "scripts")
    if scripts not in sys.path:
        sys.path.insert(0, scripts)
    return importlib.import_module(name)


def _classes(classes):
    """(names excluded as a class, {symbol: reason} left out by name), or ValueError. A mistyped key would put ETH in the
    book without a word, so the two names the list must have are looked for."""
    exclude = classes.get("exclude") if isinstance(classes, dict) else None
    left_out = classes.get("left_out", {}) if isinstance(classes, dict) else None
    if not isinstance(exclude, dict) or not isinstance(left_out, dict) or not {"BTC", "ETH"} <= set(exclude):
        raise ValueError("the classes list needs exclude, with BTC and ETH in it, and left_out, each {name: reason}")
    if any(not name.endswith("USDT") for name in left_out) or not all({**exclude, **left_out}.values()):
        raise ValueError("every name in the classes list needs a reason, and left_out takes symbols that end in USDT")
    return set(exclude), dict(left_out)


def _types(root):
    """{symbol: Binance's underlyingType} from its lists on file: the universe's listings, then the long store's census."""
    out = {}
    try:
        with open(os.path.join(root, "data", "binance_listings.csv"), newline="", encoding="utf-8") as handle:
            out.update({row["symbol"]: row.get("underlying_type") or "" for row in csv.DictReader(handle)})
    except OSError:
        pass
    try:
        with open(os.path.join(root, "data", "panel_xs_long", "census.json"), encoding="utf-8") as handle:
            census = json.load(handle).get("symbols", {})
    except (OSError, ValueError):  # check_panel_long refuses a store without a census
        census = {}
    out.update({symbol: row["underlying_type"] for symbol, row in census.items() if row.get("underlying_type")})
    return out


def _panel_files(folder):
    """{symbol: path} of the USDT perps from Binance in data/panel_xs. The other venues' files stay closed."""
    if not os.path.isdir(folder):
        return {}
    return {name[len("binance_"):-len(".csv")]: os.path.join(folder, name) for name in sorted(os.listdir(folder))
            if name.startswith("binance_") and name.endswith("USDT.csv")}


def _frames(parts, unknown, left_out, no_tail, kept):
    """Bars from {contract: [frames of days]}."""
    btc = [contract for contract in parts if contract.split("__life")[0] == "BTCUSDT"]
    if btc != ["BTCUSDT"]:
        raise ValueError(f"BTCUSDT has to be one unbroken contract on file, not {len(btc)}")
    blocks = {c: [(np.array(list(f["date"]), dtype="datetime64[D]").astype(np.int64),
                   f[list(COLUMNS)].to_numpy(dtype=float)) for f in frames if len(f)] for c, frames in parts.items()}
    first = min(days[0] for found in blocks.values() for days, _ in found)
    last = max(days[-1] for found in blocks.values() for days, _ in found)
    names = sorted(c for c in blocks if c != "BTCUSDT")
    cube = np.full((len(COLUMNS), last - first + 1, len(names) + 1), np.nan)
    for at, contract in enumerate([*names, "BTCUSDT"]):
        for days, values in blocks[contract]:
            cube[:, days - first, at] = values.T
    index = pd.date_range(pd.Timestamp(np.datetime64(int(first), "D")), periods=last - first + 1, freq="D")
    made = [pd.DataFrame(block[:, :-1].copy(), index=index, columns=names) for block in cube]
    with np.errstate(invalid="ignore"):
        move = cube[0, 1:, :-1] / cube[0, :-1, :-1]
        far = (move > JUMP) | (move < 1 / JUMP)
    jumps = [(names[c], index[d + 1].strftime("%Y-%m-%d"), float(move[d, c])) for d, c in zip(*np.nonzero(far))]
    return Bars(*made, btc_close=pd.Series(cube[0, :, -1], index=index), btc_funding=pd.Series(cube[4, :, -1], index=index),
                unknown_class=unknown, jumps=jumps, left_out=left_out, no_tail=no_tail, kept=kept)


# ---------------------------------------------------------------- whether the panel has a day yet
def appended(root):
    """The last day scripts/append_panel_xs.py is done with, or "" when its state does not say one. Every name has been asked
    for that day and all before it by then, and one without a bar three times. To be read before the bars: done while they are
    being read, it would speak for bars that were not there yet."""
    try:
        with open(os.path.join(root, "ops", "panel_append_state.json"), encoding="utf-8") as handle:
            state = json.load(handle)
    except (OSError, ValueError):
        return ""
    day = state.get("day") if isinstance(state, dict) and state.get("done") is True else ""
    return day if isinstance(day, str) else ""


def lost_scores(root):
    """The LS2 score records that ops/results_ledger.jsonl has a line for and that are not on disk. The study is scored once
    (§14), so such a file is put back and not made again, and until then nobody knows which rule the desk is to hold."""
    lost = []
    try:
        with open(os.path.join(root, "ops", "results_ledger.jsonl"), encoding="utf-8") as handle:
            for line in handle:
                try:
                    path = json.loads(line).get("path")
                except (ValueError, AttributeError):
                    continue  # a line cut off by a crash; the others still count
                if str(path).startswith("results/") and str(path).endswith("_ls2_score.json") and path not in lost:
                    lost.append(path)
    except OSError:
        return []
    return [path for path in lost if not os.path.exists(os.path.join(root, path))]


def day_on_file(bars, day, now, done=""):
    """Whether a contract without a bar of that day did not trade on it. Otherwise its bar may still come.

    now    the time, a datetime with its zone
    done   appended(): with that day or a later one done, every bar there is has been stored. Without it GRACE_HOURS have to be
           over and READY_SHARE of the usual number of contracts to have the day
    The panel is written one name after the other, for most of an hour after midnight and for as long after an outage, when
    half the names can have days that the other half lacks. So what is usual is the most that any of the USUAL_DAYS days
    through this one has: days half written are no yardstick for each other.
    """
    day = pd.Timestamp(day)
    if day not in bars.close.index:
        return False
    have, usual = _count(bars, day)
    if f"{day:%Y-%m-%d}" <= done:
        return have >= DONE_SHARE * usual > 0
    return have >= READY_SHARE * usual > 0 and now >= _hour(day, 24 + GRACE_HOURS)


def _count(bars, day):
    """(contracts with a bar of that day, the most that any of the USUAL_DAYS days through it has)."""
    count = bars.close.loc[day - pd.Timedelta(days=USUAL_DAYS - 1):day].notna().sum(axis=1)
    return int(count.iloc[-1]), int(count.max())


def list_waits_for(bars, t, now, done=""):
    """What the list of Monday t has to wait for before anyone can say who is tradeable, in words, or None.

    Two things: Monday's bar, as day_on_file has it, with BTC's. And days that the panel lacks before it: a contract that
    traded all along fails §4 when bars of it are missing. scripts/refill_panel_xs.py fills such holes hour by hour, so they
    are waited for while more than 1 - READY_SHARE of the contracts are kept out by them alone; from MAKE_DO_HOUR on the
    Tuesday, as a hole may have nothing to fill it, while more than 1 - MAKE_DO_SHARE are.
    """
    t = pd.Timestamp(t)
    if t not in bars.close.index or not bars.btc_close[t] > 0:
        return f"no BTC bar of {t:%Y-%m-%d} yet"
    if not day_on_file(bars, t, now, done):
        return "Monday's bar ({:%Y-%m-%d}) is not complete on file: {} contracts have it, and up to {} had one".format(
            t, *_count(bars, t))
    out, of = kept_out(bars, t)
    if of - out < (MAKE_DO_SHARE if now >= _hour(t, 24 + MAKE_DO_HOUR) else READY_SHARE) * of:
        return f"days are missing from the bars of {out} of {of} contracts, and would keep them off the list of {t:%Y-%m-%d}"
    return None


def kept_out(bars, t):
    """(how many symbols missing bars alone keep out of §4 at t, how many were looked at). Looked at are those with a bar of t
    and one from before the days that count. A day without volume has a bar and is no missing one."""
    row, days = _row(bars, t), MIN_AGE + pl.SPLIT_DAYS
    has = bars.close.iloc[:row + 1].notna().T.groupby([c.split("__life")[0] for c in bars.close.columns]).any().T.to_numpy()
    if row < days:
        return 0, 0
    has = has[row - days + 1:, has[row] & has[:row - days + 1].any(axis=0)]
    gone = np.vstack([np.zeros(has.shape[1], dtype=int), np.cumsum(~has, axis=0)])
    split = (gone[pl.SPLIT_DAYS:] - gone[:-pl.SPLIT_DAYS] == pl.SPLIT_DAYS).any(axis=0)  # its age starts again after these
    returns = (has[-WINDOW:] & has[-WINDOW - 1:-1]).sum(axis=0)
    out = (split | ~has[-WEEK:].all(axis=0) | (has[-ADV_DAYS:].sum(axis=0) < ADV_TRADED) | (returns < MIN_RETURNS))
    return int(out.sum()), has.shape[1]


def _hour(day, hours):
    return pd.Timestamp(day, tz="UTC") + pd.Timedelta(hours=hours)


# ---------------------------------------------------------------- who is in, at t
def traded(bars):
    """Date x contract, True on a traded day: a close, volume_usd above 0 and, where high and low exist, high above low."""
    return pd.DataFrame(_traded(bars, 0, len(bars.close)), index=bars.close.index, columns=bars.close.columns)


def tradeable(bars, t):
    """The contracts that pass §4 rules 1 to 5 at t, sorted. Rule 1 (the class) was applied when the bars were loaded."""
    past = _Past(bars, _row(bars, t))
    return past.names(past.passes(past.last))


def eligible(bars, t):
    """The contracts that pass §4 rules 1 to 6 at t, sorted: tradeable, with 6 of the last 7 daily funding sums on file."""
    past = _Past(bars, _row(bars, t))
    return past.names(past.passes(past.last, funded=True))


def listed_days(bars, t):
    """Days from each contract's first traded day to t, for the contracts that had one by t. Its log is the AGE signal."""
    past = _Past(bars, _row(bars, t))
    return pd.Series(past.last - past.first[past.ever], index=bars.close.columns[past.ever])


def contract(bars, name, t):
    """The column a list's name stands for at t: RIVER or RIVERUSDT gives RIVERUSDT, or the symbol's newest life that has
    traded by t. None when the bars have no such contract."""
    symbol = str(name).split("__life")[0]
    symbol = symbol if symbol.endswith("USDT") else symbol + "USDT"
    age = listed_days(bars, t)
    age = age[[c.split("__life")[0] == symbol for c in age.index]]
    return None if age.empty else age.idxmin()


def median_volume(bars, t, names):
    """30-day median volume_usd at t, USDT a day, of any contracts: risk()'s adv, also for one that is not tradeable at t.
    NaN for a contract without a bar in those days, and for one the bars do not have."""
    at = bars.close.columns.get_indexer(pd.Index(names, dtype=object))
    out = np.full(len(at), np.nan)
    out[at >= 0] = _median_volume(bars, _row(bars, t), at[at >= 0])
    return pd.Series(out, index=names, dtype=float)


def _median_volume(bars, row, at):
    """Over the days with a bar; a flat bar counts as a day of 0."""
    volume = bars.volume_usd.iloc[max(0, row - ADV_DAYS + 1):row + 1].to_numpy(dtype=float)[:, at]
    out, some = np.full(len(at), np.nan), ~np.isnan(volume).all(axis=0)
    if some.any():
        out[some] = np.nanmedian(volume[:, some], axis=0)
    return out


class _Past:
    """The bars through one calendar row, and §4's rules 2 to 6 on any row of them. Nothing later is read."""

    def __init__(self, bars, last):
        self.bars, self.last = bars, last
        self.traded = _traded(bars, 0, last + 1)
        self.ever = self.traded.any(axis=0)
        self.first = self.traded.argmax(axis=0)

    def names(self, mask):
        return sorted(self.bars.close.columns[mask])

    def passes(self, row, funded=False):
        """A mask over the columns: who is tradeable on that row, and eligible when funded."""
        on = np.zeros(len(self.ever), dtype=bool)
        if row < MIN_AGE:
            return on  # no contract on file can be old enough
        on = (self.ever & (row - self.first >= MIN_AGE) & self.traded[row - WEEK + 1:row + 1].all(axis=0)
              & (self.traded[row - ADV_DAYS + 1:row + 1].sum(axis=0) >= ADV_TRADED))
        has = self.bars.close.iloc[row - WINDOW:row + 1].notna().to_numpy()
        on &= (has[1:] & has[:-1]).sum(axis=0) >= MIN_RETURNS
        if funded:
            on &= self.bars.funding.iloc[row - WEEK + 1:row + 1].notna().to_numpy().sum(axis=0) >= MIN_FUNDED
        on[on] = self.adv(row, on) >= MIN_ADV
        return on

    def adv(self, row, mask):
        """30-day median volume_usd of the masked columns: median_volume() of them."""
        return _median_volume(self.bars, row, np.flatnonzero(mask))

    def list_for(self, row):
        """Who was tradeable on the last Monday before that day; before the first Monday that has a list, that list."""
        weekday = self.bars.close.index[0].weekday()
        before = row - ((weekday + row - 1) % 7 + 1)  # the Monday before a Monday is a week earlier
        on = self.passes(before)
        if not on.any():
            for monday in range(-weekday % 7, self.last + 1, 7):
                first = self.passes(monday)
                if first.any():
                    return first if before < monday else on
        return on


def _traded(bars, lo, hi):
    """traded() on the calendar rows lo to hi-1, as an array."""
    close, high, low, usd = (frame.iloc[lo:hi].to_numpy(dtype=float) for frame in
                             (bars.close, bars.high, bars.low, bars.volume_usd))
    with np.errstate(invalid="ignore"):
        return (close > 0) & (usd > 0) & ((high > low) | np.isnan(high) | np.isnan(low))


def _row(bars, day):
    """The calendar row of a day, or ValueError when the bars do not have it."""
    index = bars.close.index
    row = (pd.Timestamp(day) - index[0]).days
    if not 0 <= row < len(index):
        raise ValueError(f"no bar of {pd.Timestamp(day):%Y-%m-%d}: the bars run {index[0]:%Y-%m-%d} to {index[-1]:%Y-%m-%d}")
    return row


# ---------------------------------------------------------------- risk, at t
def risk(bars, t):
    """§5's estimates over the 90 days t-89..t, one row per tradeable contract, sorted.

    beta   slope of the coin's daily return on BTC's, 2/3 of it plus 1/3 of the median slope across the rows
    gamma  slope on ALT in a regression on a constant, BTC and ALT
    s      standard deviation of that regression's residual (n-1 in the denominator), a fraction per day
    adv    30-day median volume_usd, USDT a day

    Daily returns are clipped to +-30% here and nowhere else. ALT is each day's mean of coin minus BTC over the names
    tradeable on the last Monday before that day.
    """
    past = _Past(bars, _row(bars, t))
    on = past.passes(past.last)
    if not on.any():
        return pd.DataFrame(columns=["beta", "gamma", "s", "adv"], dtype=float)
    lo, hi = past.last - WINDOW + 1, past.last + 1
    close, btc = bars.close.iloc[lo - 1:hi].to_numpy(dtype=float), bars.btc_close.iloc[lo - 1:hi].to_numpy(dtype=float)
    coins, btc = np.clip(close[1:] / close[:-1] - 1, -CLIP, CLIP), np.clip(btc[1:] / btc[:-1] - 1, -CLIP, CLIP)
    lists = {}
    for row in range(lo, hi):  # a list lasts from one Tuesday to the next Monday
        lists.setdefault((bars.close.index[0].weekday() + row - 1) // 7, []).append(row)
    alt = np.full(WINDOW, np.nan)
    for rows in lists.values():
        at = np.array(rows) - lo
        alt[at] = _mean(coins[at][:, past.list_for(rows[0])] - btc[at, None])
    coins = coins[:, on]
    beta, _ = _fit(coins, btc)
    slopes, spread = _fit(coins, btc, alt)
    return pd.DataFrame({"beta": 2 / 3 * beta[0] + 1 / 3 * np.nanmedian(beta[0]), "gamma": slopes[1], "s": spread,
                         "adv": past.adv(past.last, on)}, index=bars.close.columns[on]).sort_index()


def _mean(values):
    """The mean of each row over the values it has; NaN for a row without any."""
    has = ~np.isnan(values)
    with np.errstate(invalid="ignore"):
        return np.where(has, values, 0.0).sum(axis=1) / has.sum(axis=1)


def _fit(y, *xs):
    """Least squares of each column of y on a constant and xs, over the rows where all of them have a value:
    (slopes, one row per x; standard deviation of the residual)."""
    x = np.column_stack([np.ones(len(y)), *xs])
    use = ~np.isnan(y) & ~np.isnan(x).any(axis=1)[:, None]
    slopes, spread = np.full((len(xs), y.shape[1]), np.nan), np.full(y.shape[1], np.nan)
    patterns, member = np.unique(use, axis=1, return_inverse=True)  # names with the same missing days are fitted together
    member = np.ravel(member)
    for number, rows in enumerate(patterns.T):
        at = np.flatnonzero(member == number)
        if rows.sum() <= x.shape[1]:
            continue
        got = np.linalg.lstsq(x[rows], y[rows][:, at], rcond=None)[0]
        slopes[:, at], spread[at] = got[1:], (y[rows][:, at] - x[rows] @ got).std(axis=0, ddof=1)
    return slopes, spread


def alt_return(bars, d0, d1):
    """The alts as a group from the close of d0 to the close of d1: the equal-weight mean of (return minus BTC's return),
    a fraction. The names are those tradeable on the last Monday before d0, so (e, x) uses the list of t. A name that
    stopped trading in between counts to its last traded close."""
    first, last = _row(bars, d0), _row(bars, d1)
    on = _Past(bars, first).list_for(first)
    if not on.any():
        return float("nan")
    price = _carried(bars, first, last + 1, np.flatnonzero(on))
    btc = bars.btc_close.iloc[[first, last]].to_numpy(dtype=float)
    return float(np.nanmean(price[-1] / price[0] - 1) - (btc[1] / btc[0] - 1))


def _carried(bars, lo, hi, at):
    """The last traded close on or before each calendar row lo to hi-1, for the columns at.

    Looks back SPLIT_DAYS rows: a longer stop ends a contract's life, so there is nothing older to carry.
    """
    start = max(0, lo - pl.SPLIT_DAYS)
    close = np.where(_traded(bars, start, hi)[:, at], bars.close.iloc[start:hi].to_numpy(dtype=float)[:, at], np.nan)
    seen = np.maximum.accumulate(np.where(np.isnan(close), 0, np.arange(hi - start)[:, None]), axis=0)
    return np.take_along_axis(close, seen, axis=0)[lo - start:]


# ---------------------------------------------------------------- the book, from scores to weights
def pick(score, held_long, held_short):
    """(longs, shorts): k = round(0.2 n) contracts a side, each best first (§8).

    score       one finite number per eligible contract; higher is a better long
    held_long, held_short   last week's sides. A held name that still has a score stays while its rank from its own
                side's end is at most floor(1.5 k); if more than k qualify the best ranked stay. The places left go to the
                best-ranked names not held on that side
    There is one order, from the highest score down with equal scores by symbol, and the shorts are read from its other
    end: no name is on both sides.
    """
    score = score if score.index.is_monotonic_increasing else score.sort_index()
    value, names = score.to_numpy(dtype=float), score.index.to_numpy()
    if not np.isfinite(value).all() or not score.index.is_unique:
        raise ValueError("pick needs one finite score per contract")
    k = int(round(FRACTION * len(names)))
    order = names[np.argsort(-value, kind="stable")].tolist()
    return _side(order, held_long, k), _side(order[::-1], held_short, k)


def _side(order, held, k):
    held = set(held)
    stay = [name for name in order[:int(BAND * k)] if name in held][:k]
    chosen = set(stay) | set([name for name in order if name not in held][:k - len(stay)])
    return [name for name in order if name in chosen]


def clip_s(s):
    """s clipped to the 10th and 90th percentiles of the names given (linear between two): give it risk()'s whole s
    column, then hand the result to weights()."""
    low, high = np.percentile(s.to_numpy(dtype=float), [10, 90])
    return s.clip(low, high)


def weights(longs, shorts, s_clipped):
    """Signed weights in units of one full side, longs first: proportional to 1/s within a side, at most
    min(1.5/k, 12.5%) a name, the two sides equal (§8).

    What the cap cuts goes pro rata to the side's uncapped names. With every name at the cap the rest of the side stays
    uninvested, so 3 names make 37.5% of a side. The larger side is scaled down to the smaller one, and a side without a
    name leaves both at zero.
    """
    names = [*longs, *shorts]
    if len(set(names)) != len(names):
        raise ValueError("a name twice in the book")
    s = _of(s_clipped, names, "s")
    if not (np.isfinite(s).all() and (s > 0).all()):
        raise ValueError("a name in the book has no s above 0")
    sides = [_capped(1 / part) for part in (s[:len(longs)], s[len(longs):])]
    full = min(side.sum() for side in sides)
    sides = [side * (full / side.sum()) if len(side) else side for side in sides]
    return pd.Series(np.concatenate([sides[0], 0.0 - sides[1]]), index=names, dtype=float)


def _capped(share):
    """Shares of one side from raw sizes: they sum to 1 unless every name is at the cap."""
    k = len(share)
    if not k:
        return share
    cap, free, out = min(EQUAL_CAP / k, NAME_CAP), np.ones(k, dtype=bool), share / share.sum()
    while True:
        over = free & (out > cap)
        if not over.any():
            return np.minimum(out, cap)
        free &= ~over
        out[over] = cap
        if free.any():
            out[free] = share[free] * ((1 - cap * (k - free.sum())) / share[free].sum())


def hedge(w, beta):
    """h, the BTC position that takes out the book's beta, in w's units: minus the sum of w * beta. beta needs every name
    in w."""
    return -float(w.to_numpy(dtype=float) @ _of(beta, w.index, "beta"))


def trade_cost(w_new, h_new, w_old, h_old, adv, mult=1.0):
    """What the trades at one close cost, in w's units: a positive number per name in either book, plus BTC.

    w_old, h_old   last week's book as it stands at that close: drifted(). An empty Series and 0.0 before the first week
    w_new, h_new   the new one. An empty Series and 0.0 for the final exit
    adv            30-day median volume_usd known before the trade: median_volume() at t, of every name in either book, as
                   a name that has just left the tradeable list pays by its volume too. One without any pays the thin rate
    mult           2.0 for the run with costs doubled
    """
    new, old = dict(zip(w_new.index, w_new.to_numpy(dtype=float))), dict(zip(w_old.index, w_old.to_numpy(dtype=float)))
    names = [*new, *(name for name in old if name not in new)]
    volume = np.append(adv.to_numpy(dtype=float), np.nan)[adv.index.get_indexer(pd.Index(names))]
    traded_size = np.array([abs(new.get(name, 0.0) - old.get(name, 0.0)) for name in names] + [abs(h_new - h_old)])
    with np.errstate(invalid="ignore"):
        rate = np.append(np.where(volume >= LIQUID_ADV, RATE_LIQUID, RATE_THIN), RATE_BTC)
    return pd.Series(traded_size * rate * mult, index=[*names, BTC])


# ---------------------------------------------------------------- what the book earns
def mark(bars, d, entry, w, h, beta, charges=True):
    """One day of one book: {part: Series over w's names, then BTC}, gains positive, in w's units.

    d        the day, whose result runs from the close of d-1 to the close of d
    entry    e, the day whose close the book was entered at; d is after it
    w, h     the book at that close. Units are fixed there: a position's size on day d is n = w * close(d-1)/close(e)
    beta     risk().beta of the week's Monday. Its index is the week's tradeable list, which the group mean and the
             median funding are taken over, so it must not be cut to the names held

    price    n * r, the whole result of the price. price = btc + group + pick, on every row
    btc      n * beta * r_btc; the BTC row is the hedge
    group    n * (that day's mean over the tradeable names of r_j - beta_j * r_btc)
    pick     what is left: price - btc - group
    funding  -n * f(d)
    charges  0 or less: a day without funding on file pays the day's median absolute funding across the tradeable names on
             n, whichever side it is on; a settled contract pays 5% of w. charges=False takes both off
    unfunded 1 where the day's funding was missing, else 0
    settled  1 on the day a contract leaves as settled, else 0

    A day without a trade has no return: the last traded close stands, as the entry price too when e is such a day. After
    the third one in a row, counted from e, the contract has left at that close, and later days are zero for it. One that
    stops on the last one or two days of the week leaves by the ordinary exit, at its last traded close and without the
    5%. The group mean is over the names that traded that day. When no tradeable name has funding for d, the charge takes
    the last earlier day's median.

    The result of a day is the same whether it is asked for that evening or a month later: only bars through d are read.
    ValueError: no BTC close on one of the days, or no price to enter at.
    """
    got = _days(bars, _row(bars, entry), _row(bars, d), _row(bars, d), w, h, beta, charges)
    return {part: pd.Series(values[0], index=[*w.index, BTC]) for part, values in got.items()}


def week(bars, t, w, h, beta, charges=True):
    """The week of the book chosen on Monday t: mark() summed over e+1..x, with e = t+1 and x = t+8. The same keys.

    Before trading costs, which trade_cost gives: net = price + funding + charges, summed over the rows, less the costs.
    Every part is linear in w and h (charges in their size), so a run of many books over one week can ask once, with w = 1
    for every tradeable name and h = 1, and multiply.
    """
    t = pd.Timestamp(t)
    got = _days(bars, _row(bars, t + pd.Timedelta(days=1)), _row(bars, t + pd.Timedelta(days=2)),
                _row(bars, t + pd.Timedelta(days=WEEK + 1)), w, h, beta, charges)
    return {part: pd.Series(values.sum(axis=0), index=[*w.index, BTC]) for part, values in got.items()}


def drifted(bars, d, entry, w, h):
    """(w, h) as they stand at the close of d, in the units of the entry: each position times its price over the entry's.
    A settled contract is at 0: it has left, so it costs nothing more to sell."""
    e, last = _row(bars, entry), _row(bars, d)
    price, left = _held(bars, e, last, w)
    btc = _btc(bars, e, last)
    return pd.Series(w.to_numpy(dtype=float) * price[-1] * ~left[-1], index=w.index), float(h * btc[-1] / btc[0])


def _held(bars, e, last, w):
    """The held names on rows e..last: (last traded close over the entry's, whether the name has left as settled)."""
    at = bars.close.columns.get_indexer(w.index)
    if (at < 0).any():
        raise KeyError(f"not in the bars: {[name for name, a in zip(w.index, at) if a < 0]}")
    price = _carried(bars, e, last + 1, at)
    if np.isnan(price[0]).any():
        raise ValueError(f"no traded close to enter at on {bars.close.index[e]:%Y-%m-%d}: "
                         f"{[name for name, p in zip(w.index, price[0]) if np.isnan(p)]}")
    shut = ~_traded(bars, e, last + 1)[:, at]
    run, left = np.zeros(len(at), dtype=int), np.zeros(shut.shape, dtype=bool)
    for row, day in enumerate(shut):
        run = (run + 1) * day
        left[row] = (left[row - 1] if row else False) | (run >= SETTLE_DAYS)
    return price / price[0], left


def _btc(bars, e, last):
    close = bars.btc_close.iloc[e:last + 1].to_numpy(dtype=float)
    if not (close > 0).all():
        raise ValueError(f"no BTC close on {bars.close.index[e + int(np.argmin(close > 0))]:%Y-%m-%d}")
    return close


def _days(bars, e, first, last, w, h, beta, charges):
    """mark()'s parts for the calendar rows first..last: {part: day x position}, the hedge in the last column."""
    if not e < first <= last:
        raise ValueError("a book earns from the day after its entry")
    size, slope = w.to_numpy(dtype=float), _of(beta, w.index, "beta")
    price, left = _held(bars, e, last, w)
    btc = _btc(bars, e, last)
    day = slice(first - e, last - e + 1)  # rows of the arrays that start at e
    before = slice(first - e - 1, last - e)

    r_btc = btc[day] / btc[before] - 1
    open_ = ~left[before]
    n = size * price[before] * open_
    r = price[day] / price[before] - 1
    n_btc = h * btc[before] / btc[0]

    alts = bars.close.columns.get_indexer(beta.index)
    on_file, alts = alts >= 0, alts[alts >= 0]
    level = _carried(bars, first - 1, last + 1, alts)
    moved = np.where(_traded(bars, first, last + 1)[:, alts], level[1:] / level[:-1] - 1, np.nan)
    group = np.nan_to_num(_mean(moved - beta.to_numpy(dtype=float)[on_file] * r_btc[:, None]))

    paid = bars.funding.iloc[first:last + 1].to_numpy(dtype=float)[:, bars.close.columns.get_indexer(w.index)]
    paid_btc = bars.btc_funding.iloc[first:last + 1].to_numpy(dtype=float)
    paid, n_all = np.column_stack([paid, paid_btc]), np.column_stack([n, n_btc])
    unfunded = np.isnan(paid) & (n_all != 0)
    settled = np.column_stack([left[day] & open_ & (size != 0), np.zeros(len(r_btc), dtype=bool)])
    out = {"price": np.column_stack([n * r, n_btc * r_btc]),
           "btc": np.column_stack([n * slope * r_btc[:, None], n_btc * r_btc]),
           "group": np.column_stack([n * group[:, None], np.zeros(len(r_btc))])}
    out["pick"] = out["price"] - out["btc"] - out["group"]
    out["funding"] = -n_all * np.nan_to_num(paid)
    out["charges"] = np.zeros(n_all.shape)
    if charges:
        out["charges"] -= SETTLE_CHARGE * np.abs(np.append(size, 0.0)) * settled
        for row in np.flatnonzero(unfunded.any(axis=1)):
            out["charges"][row] -= np.abs(n_all[row]) * _median_funding(bars, first + row, alts) * unfunded[row]
    out["unfunded"], out["settled"] = unfunded.astype(float), settled.astype(float)
    return out


def _median_funding(bars, row, at):
    """The median absolute funding of the columns at on that day, or on the last day before it that any of them has."""
    for day in range(row, -1, -1):
        paid = bars.funding.iloc[day].to_numpy(dtype=float)[at]
        if not np.isnan(paid).all():
            return float(np.nanmedian(np.abs(paid)))
    raise ValueError(f"no funding on file through {bars.close.index[row]:%Y-%m-%d}: a missing day cannot be charged")


def _of(values, names, what):
    """values for the names, in their order. A name without one is a KeyError, never a zero."""
    at = values.index.get_indexer(pd.Index(names))
    got = values.to_numpy(dtype=float)[at]
    if (at < 0).any() or np.isnan(got).any():
        raise KeyError(f"no {what} for {[name for name, a, v in zip(names, at, got) if a < 0 or np.isnan(v)]}")
    return got
