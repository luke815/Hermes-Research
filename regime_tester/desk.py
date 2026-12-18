"""The paper desk: one long/short list a week, sized, marked, braked and judged on paper (LS2_PREREG.md, sections 15-17).

It places no order and holds no key. Everything here is a function of the bars, the frozen targets and the rows already
booked: nothing is written, no vendor is asked and the clock is an argument. scripts/desk_run.py reads and writes the
files. Weights, costs, funding and settlement are regime_tester/ls_core.py's, and no rule of it is repeated here. "§"
means a section of the pre-registration.

A week. The list of Monday t is frozen on Tuesday, entered at Tuesday's close (entry = t+1) and left at the next
Tuesday's close (exit = t+8), or changed there into the next list. A day is dated by its bar, so the day d closes at 24:00
UTC of d and is booked after that. Dates are YYYY-MM-DD strings.

Units
  targets, trades, positions   every _pct is percent of the book as it stood at the week's entry close, after the old
                   book's last mark and before the costs of that close. 10% a side is 10% of the book of that moment
  nav              parts and index in index points. An epoch starts at 100, so a point is 1% of the book it started with,
                   and each day's index is the last one plus that day's parts. base is the index the open week's percents
                   are taken on
  key desk         day: percent of the last close's book. week: of the book at entry. start: of the epoch's first book

What is booked stands. A price the panel corrects later stays as booked, and the next day is measured from the booked
price. Only funding that was missing is replaced, while the week is open and for REFUND_DAYS after its exit.
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone

import numpy as np
import pandas as pd

from regime_tester import ls_core as ls
from regime_tester.panel_long import SPLIT_DAYS, life_id, shift

ALT_LS, THREE, FUNDING = "ALT_LS", "LS2_THREE", "LS2_FUNDING"
BOOKS = {THREE: "three", FUNDING: "funding"}  # the LS2 books' ids in its score record and its ledger, in §15's order
RANKED = {THREE: "three rankings averaged", FUNDING: "funding alone"}
LOOKS = {26: 4.05, 52: 2.86, 78: 2.34, 104: 2.02}  # §17: counted weeks, and the t that confirms there
STOP_FROM = 52  # the first look that stops the desk on a mean at or below 0
SIDE_MAX, BRAKE_MAX = 10, 10  # §16 and §17; a config may ask for less, never for more
REFUND_DAYS = 3  # days after the exit in which missing funding is still replaced by the real value
TOLERANCE = 1e-6  # percent of the book: how far parts, positions and index may differ
BIG_MOVE = 5.0  # times in a day: booked, and flagged
PRICE_GAP = 0.005  # between a booked entry price and the panel's later one: flagged
PARTS = ("long_group", "long_pick", "short_group", "short_pick", "btc", "funding", "costs")

CONFIG = {"enabled": bool, "epoch": int, "first_rule": (str, type(None)), "side_pct": (int, float), "brake_pct": (int, float)}
TRADE_FIELDS = ("epoch", "week", "date", "kind", "symbol", "contract", "action", "from_pct", "to_pct", "price", "price_date",
                "rate_bps", "cost_pct")
POSITION_FIELDS = ("epoch", "week", "date", "symbol", "contract", "side", "weight_pct", "entry", "mark", "mark_date",
                   "price_pct", "btc_pct", "group_pct", "pick_pct", "funding_pct", "missing_pct", "settled_pct",
                   "funding_rate", "unfunded", "flags")
NAV_FIELDS = ("epoch", "date", "week", "rule", "status", "index", *PARTS, "total", "peak", "drawdown_pct", "base", "event",
              "config_epoch")  # the last: the highest epoch ops/desk.json had shown when the day was booked
TEXT = {"week", "date", "kind", "symbol", "contract", "action", "price_date", "side", "mark_date", "flags", "rule", "status",
        "event"}
WHOLE = {"epoch", "unfunded", "config_epoch"}


class BadConfig(ValueError):
    """ops/desk.json cannot be used: no new targets, and the open book goes on under its frozen config."""


def midnight(day):
    """The start of a UTC day, which is the close of the day before."""
    return datetime.fromisoformat(day).replace(tzinfo=timezone.utc)


def deadline(week):
    """The entry close of a Monday's list: nothing is frozen for that week from here on."""
    return midnight(shift(week, 2))


def weekday(day):
    return datetime.fromisoformat(day).weekday()


def say_day(day):
    return f"{datetime.fromisoformat(day):%a} {int(day[8:])} {datetime.fromisoformat(day):%b}"


# ---------------------------------------------------------------- which rule, and its config
def read_config(text):
    """ops/desk.json, or BadConfig. A key that is missing, unknown or of another kind is refused, so a typing error cannot
    quietly leave a setting at some default."""
    try:
        got = json.loads(text)
    except ValueError as exc:
        raise BadConfig(f"not JSON: {exc}") from None
    if not isinstance(got, dict) or set(got) != set(CONFIG):
        raise BadConfig(f"the keys have to be {', '.join(CONFIG)}")
    for key, kind in CONFIG.items():
        if not isinstance(got[key], kind) or (isinstance(got[key], bool) and kind is not bool):
            raise BadConfig(f"{key} cannot be {got[key]!r}")
    if got["epoch"] < 1 or got["first_rule"] not in (ALT_LS, None):
        raise BadConfig(f"epoch starts at 1 and first_rule is {ALT_LS} or null")
    for key, most in (("side_pct", SIDE_MAX), ("brake_pct", BRAKE_MAX)):
        if not 0 < got[key] <= most:
            raise BadConfig(f"{key} has to be above 0 and at most {most}, the pre-registered size")
    return got


def verdicts(record):
    """{"three": verdict, "funding": verdict} of an LS2 score record. ValueError when it does not have both."""
    books = record.get("books")
    if isinstance(books, dict):
        books = [{"id": name, **book} for name, book in books.items() if isinstance(book, dict)]
    got = {book.get("id"): book.get("verdict") for book in books or () if isinstance(book, dict)}
    if not all(isinstance(got.get(book), str) for book in BOOKS.values()):
        raise ValueError("the score record does not give a verdict for both books")
    return {book: got[book] for book in BOOKS.values()}


def choose_rule(verdict, first_rule):
    """§15: the rule to hold, or None for a flat desk. verdict is verdicts(), or None before LS2 is scored."""
    if verdict is None:
        return first_rule
    for wanted in ("PASS", "NOT PROVEN"):
        for rule, book in BOOKS.items():
            if verdict[book] == wanted:
                return rule
    return None


def label(rule, verdict=None, confirmed=False):
    """The label §15 gives a rule. A live record never changes ALT_LS's: it has already failed its test (§17)."""
    if rule is None:
        return None
    if rule == ALT_LS:
        return "failed_history"
    return "confirmed" if confirmed else "on_trial" if verdict == "PASS" else "not_proven"


def next_epoch(last, config, rule):
    """The epoch of the next targets: the last ones' while rule and config epoch are the same, else a new one (§15)."""
    if last is None:
        return config["epoch"]
    if (last.config["epoch"], last.rule) == (config["epoch"], rule):
        return last.epoch
    return max(last.epoch + 1, config["epoch"])


# ---------------------------------------------------------------- Monday's list to frozen targets
def freeze(bars, t, rule, rows, config, epoch, frozen_at, verdict=None, late=frozenset()):
    """The targets of the week of Monday t: which rows of its list are traded, at what weight, and what marking needs.

    rows     the list: symbol, side, listed_at, and rs30 (ALT_LS) or rank (LS2) for the reason shown
    late     alt_ls_board.LATE: (week, side, symbol) known to have been added after the entry close
    Reads nothing dated after t. One side without a name leaves the book empty, as §8 keeps the sides equal. lost names the
    coins that only missing bars kept out (lost_to_holes): a list that is thin for that reason says so, for good.
    """
    entry, table = shift(t, 1), ls.risk(bars, t)
    lost, _ = lost_to_holes(bars, t)
    sides, dropped, seen, places = {"long": [], "short": []}, [], set(), _places(bars, t, table.index)
    for row in rows:
        name, column = plain(row["symbol"]), ls.contract(bars, row["symbol"], t)
        why = None
        if (t, row["side"], row["symbol"]) in late:
            why = "added to the list after its entry close"
        elif (row.get("listed_at") or "")[:10] > entry:
            why = f"listed on {say_day(row['listed_at'][:10])}, after the entry day"
        elif column is None or column not in table.index:
            why = next((one["reason"] for one in lost if one["symbol"] == name), None) or _not_tradeable(bars, column, t)
        elif column in seen:
            why = "on the list twice"
        if why:
            dropped.append({"symbol": name, "side": row["side"], "reason": why})
            continue
        seen.add(column)
        sides[row["side"]].append({"symbol": name, "contract": column, "side": row["side"],
                                   "reason": _reason(rule, row, places.get(column), len(places))})
    if not sides["long"] or not sides["short"]:
        dropped += [{"symbol": p["symbol"], "side": p["side"], "reason": "the other side has no name, and the sides are equal"}
                    for side in sides.values() for p in side]
        sides, w, h = {"long": [], "short": []}, pd.Series(dtype=float), 0.0
    else:
        w = ls.weights(*([p["contract"] for p in side] for side in sides.values()), ls.clip_s(table["s"])) * config["side_pct"]
        h = ls.hedge(w, table["beta"])
    held = [{**p, "weight_pct": float(w[p["contract"]]),
             **{k: float(table.at[p["contract"], k]) for k in ("beta", "gamma", "s")}} for side in sides.values() for p in side]
    return {"schema": 1, "week": t, "entry_date": entry, "exit_date": shift(t, ls.WEEK + 1),
            "frozen_at": f"{frozen_at:%Y-%m-%dT%H:%M:%SZ}", "epoch": epoch, "rule": rule, "verdict": verdict,
            "config": dict(config), "listed": len(rows), "positions": held, "hedge_pct": h, "dropped": dropped, "lost": lost,
            "tradeable": {c: {"beta": float(row.beta), "adv": float(row.adv)} for c, row in table.iterrows()}}


def lost_to_holes(bars, t):
    """([{"symbol", "reason"}] of the coins that missing daily bars alone keep off the list of Monday t, how many would be
    tradeable with them).

    §4 is asked a second time as if every day without a bar had had one, at the last close and the coin's median volume. A day
    that the panel lacks makes a coin look untraded, and SPLIT_DAYS of them in a row start its life anew, so that it lacks the
    120 days of age for the next 120: the box was down from 2026-11-29 to 2026-12-08 and every file came back without a week.
    Looked at are the coins with a bar of t. One without had none to be found by then (ls_core.day_on_file), so it did not
    trade. A pause between a settlement and a relisting looks the same as a hole, and is counted as one.
    """
    end = bars.close.index.get_loc(pd.Timestamp(t))
    start = max(0, end - ls.MIN_AGE - ls.WINDOW)
    index, lives = bars.close.index[start:end + 1], {}
    parts = {k: getattr(bars, k).to_numpy(dtype=float)[start:end + 1]
             for k in ("close", "high", "low", "volume_usd", "funding")}
    has = ~np.isnan(parts["close"])
    for at, column in enumerate(bars.close.columns):
        if has[:, at].any():
            symbol, _, life = column.partition("__life")
            lives.setdefault(symbol, []).append((int(life or 1), at))
    names = [symbol for symbol, found in sorted(lives.items()) if has[-1, max(found)[1]]]
    made = {k: np.full((len(index), len(names)), np.nan) for k in parts}
    missing = np.zeros((len(index), len(names)), dtype=bool)
    for n, symbol in enumerate(names):
        first = len(index) + SPLIT_DAYS
        for _, at in sorted(lives[symbol], reverse=True):
            on = np.flatnonzero(has[:, at])
            if first - on[-1] - 1 < SPLIT_DAYS:
                break  # the price ended that life, and no hole
            for k in made:
                made[k][on, n] = parts[k][on, at]
            first = on[0]
        missing[first:, n] = np.isnan(made["close"][first:, n])
        if missing[:, n].any():
            volume = made["volume_usd"][-ls.ADV_DAYS:, n]
            made["volume_usd"][missing[:, n], n] = np.nanmedian(volume) if (volume >= 0).any() else np.nan
    frames = {k: pd.DataFrame(v, index=index, columns=names) for k, v in made.items()}
    whole = ls.Bars(frames["close"].ffill(), frames["high"], frames["low"], frames["volume_usd"], frames["funding"],
                    bars.btc_close[index], bars.btc_funding[index])
    would, now = ls.tradeable(whole, t), {c.split("__life")[0] for c in ls.tradeable(bars, t)}
    lost = []
    for symbol in would:
        if symbol not in now:
            gone = [str(d.date()) for d in index[missing[:, names.index(symbol)]]]
            lost.append({"symbol": plain(symbol), "reason": (
                f"its daily bar of {gone[0]} is not on file" if len(gone) == 1 else
                f"{len(gone)} of its daily bars are not on file, the first of {gone[0]} and the last of {gone[-1]}")})
    return lost, len(would)


def list_waits_for(bars, t, now, done=""):
    """What Monday's list waits for, in words, or None: what ls_core.list_waits_for says of all contracts, and then, with its
    bounds and its hour, of the coins a list can have. Those are a fifth of the contracts, and a hole in half of them alone
    would pass as a tenth."""
    short = ls.list_waits_for(bars, t, now, done)
    if short:
        return short
    lost, of = lost_to_holes(bars, t)
    late = now >= midnight(shift(t, 1)) + timedelta(hours=ls.MAKE_DO_HOUR)
    if of - len(lost) < (ls.MAKE_DO_SHARE if late else ls.READY_SHARE) * of:
        return f"{len(lost)} of {of} coins are kept off the list of {t} by missing daily bars alone: {some(lost)}"
    return None


def some(rows, most=10):
    """The symbols of some rows, the first few by name."""
    names = [row["symbol"] for row in rows]
    return ", ".join(names[:most]) + (f" and {len(names) - most} more" if len(names) > most else "")


def plain(symbol):
    """RIVER for RIVER, RIVERUSDT and RIVERUSDT__life2."""
    return str(symbol).split("__life")[0].removesuffix("USDT")


def _places(bars, t, names):
    """{contract: its place, 1 the strongest} by the 30-day move. BTC's move is the same for all, so it changes no place."""
    t = pd.Timestamp(t)
    if t - pd.Timedelta(days=30) not in bars.close.index:
        return {}
    move = (bars.close.loc[t, names] / bars.close.loc[t - pd.Timedelta(days=30), names]).dropna()
    return move.rank(ascending=False, method="first").astype(int).to_dict()


def _reason(rule, row, place, of):
    """Why the name is on the list, in words, from the list's own number. ls2_ledger.csv counts each side from its own end:
    rank 1 is the highest for a long and the lowest for a short. A row without its number is traded all the same."""
    number = row.get("rs30" if rule == ALT_LS else "rank")
    if not number:
        return f"On the list of {say_day(row['week'])}."
    if rule != ALT_LS:
        at, end = int(number), "highest" if row["side"] == "long" else "lowest"
        return f"{f'{ordinal(at)} {end}' if at > 1 else end.capitalize()} by {RANKED[rule]}."
    move = float(number)
    text = f"{'Up' if move >= 0 else 'Down'} {abs(move) * 100:.0f}% against BTC in 30 days"
    if place is None:
        return text + "."
    place, end = (place, "strongest") if row["side"] == "long" else (of - place + 1, "weakest")
    return f"{text}, {'' if place == 1 else ordinal(place) + ' '}{end} of {of}."


def ordinal(n):
    return f"{n}{'th' if 10 <= n % 100 <= 20 else {1: 'st', 2: 'nd', 3: 'rd'}.get(n % 10, 'th')}"


def _not_tradeable(bars, column, t):
    """The first rule of §4 the contract fails at t, in words."""
    if column is None:
        return "no Binance contract of it on file, or not a coin"
    age = int(ls.listed_days(bars, t)[column])
    if age < ls.MIN_AGE:
        return f"listed {age} days ago, and {ls.MIN_AGE} are needed"
    t = pd.Timestamp(t)
    on = ls.traded(bars)[column]
    month = slice(t - pd.Timedelta(days=ls.ADV_DAYS - 1), t)
    if not on.loc[month].iloc[-ls.WEEK:].all() or on.loc[month].sum() < ls.ADV_TRADED:
        return ("daily bars it has to have are not on file" if bars.close.loc[month, column].isna().any()
                else "it did not trade on every day it has to have")
    if not bars.volume_usd.loc[month, column].median() >= ls.MIN_ADV:
        return "its 30-day volume is below the floor"
    return "too few of its last 90 daily prices are on file"


class Targets:
    """One frozen week, as freeze() made it and its file holds it."""

    def __init__(self, got):
        self.got = got
        self.week, self.entry, self.exit = got["week"], got["entry_date"], got["exit_date"]
        self.epoch, self.rule, self.verdict, self.config = got["epoch"], got["rule"], got["verdict"], got["config"]
        self.held = {p["contract"]: p for p in got["positions"]}
        self.w = pd.Series({c: p["weight_pct"] for c, p in self.held.items()}, dtype=float)
        self.h = float(got["hedge_pct"])
        self.beta, self.adv = (pd.Series({c: row[k] for c, row in got["tradeable"].items()}, dtype=float)
                               for k in ("beta", "adv"))

    def symbol(self, contract):
        return contract if contract == ls.BTC else self.held[contract]["symbol"]


# ---------------------------------------------------------------- the prices a week is marked on
class View:
    """The bars of one week's own names, with everything already booked put back.

    A panel file can be corrected, filled in or split differently after a day was booked. Each booked day keeps the price
    its row has, and whether the name traded that day, so the next day is measured from the booked price and a correction
    becomes part of it. A day without a BTC close that has a later one takes the last close before it.

    ls_core ends a contract's life where a whole day lies twice or half as high as the last close, as after a change of unit,
    and a day without high and low is judged by its close alone. For a name the book holds that can be a squeeze, and §9 has
    one way out between the closes: SETTLE_DAYS days in a row without a trade. Before those are over a held name's bars
    therefore go on with its next life, so the move is booked. jumped has the (name, day) of each such step, for the flag.
    """

    def __init__(self, bars, traded, targets, rows):
        t = pd.Timestamp(targets.week)
        names, on = list(targets.beta.index), traded.loc[t]
        columns = [c if on.get(c, False) else ls.contract(bars, c, t) or f"{c} is gone" for c in names]
        end = max([bars.close.index[-1], *(pd.Timestamp(row["date"]) for row in rows[-1:])])
        index = pd.date_range(t - pd.Timedelta(days=30), end, freq="D")
        self.raw = {}
        for key in ("close", "high", "low", "volume_usd", "funding"):
            frame = getattr(bars, key).reindex(index=index, columns=columns).copy()
            frame.columns = names
            self.raw[key] = frame
        self.panel, self.columns, self.jumped = bars, dict(zip(names, columns)), set()
        for name in targets.held:
            self._go_on(traded, name, self.columns[name])
        panel_close = self.raw["close"].copy()  # as the panel has it now, for the flag on a changed entry price
        close, high, low, volume = (self.raw[k] for k in ("close", "high", "low", "volume_usd"))
        btc = bars.btc_close.reindex(index).copy()
        panel_btc = btc.copy()
        for row in rows:
            d, seen = pd.Timestamp(row["date"]), pd.Timestamp(row["mark_date"])
            if row["contract"] == ls.BTC:
                btc[d] = row["mark"]
                continue
            c = row["contract"]
            close.at[seen, c], high.at[seen, c], low.at[seen, c] = row["mark"], np.nan, np.nan
            volume.at[seen, c] = volume.at[seen, c] if volume.at[seen, c] > 0 else 1.0
            if seen < d:
                volume.loc[seen + pd.Timedelta(days=1):d, c] = 0.0
        self.btc_on_file = panel_btc.notna()
        btc.loc[:btc.last_valid_index()] = btc.loc[:btc.last_valid_index()].ffill()
        self.panel_close = panel_close.assign(**{ls.BTC: panel_btc})
        self.bars = ls.Bars(close, high, low, volume, self.raw["funding"], btc, bars.btc_funding.reindex(index))
        self.traded = ls.traded(self.bars)

    def _go_on(self, traded, name, column):
        """Put the bars of the lives that follow a held contract, without a settlement in between, into its own."""
        while column in traded.columns:
            symbol, _, life = column.partition("__life")
            after = life_id(symbol, int(life or 1) + 1)
            if after not in traded.columns or not traded[column].any() or not traded[after].any():
                return
            start = traded[after].idxmax()
            if (start - traded.index[traded[column]][-1]).days > ls.SETTLE_DAYS:
                return
            for key, frame in self.raw.items():
                late = frame.index[frame.index >= start]
                frame.loc[late, name] = getattr(self.panel, key)[after].reindex(late)
            self.jumped.add((name, str(start.date())))
            column = after

    def volume(self, contracts, day):
        """The 30-day median volume known before the close of that day, of the week's contracts."""
        known = ls.median_volume(self.panel, shift(day, -1), [self.columns[c] for c in contracts])
        return pd.Series(known.to_numpy(), index=list(contracts), dtype=float)

    def price(self, contract, day):
        """(the last traded close on or before day, its date)."""
        on = (self.btc_on_file if contract == ls.BTC else self.traded[contract]).loc[:pd.Timestamp(day)]
        if contract == ls.BTC:
            return float(self.bars.btc_close[pd.Timestamp(day)]), str(on[on].index[-1].date())
        seen = on[on].index[-1]
        return float(self.bars.close.at[seen, contract]), str(seen.date())

    def rate(self, contract, day):
        """That day's funding, a fraction per day, or None when it is not on file."""
        paid = self.bars.btc_funding if contract == ls.BTC else self.bars.funding[contract]
        got = paid.get(pd.Timestamp(day), np.nan)
        return None if np.isnan(got) else float(got)

    def has_close(self, contract, day):
        return bool(self.raw["close"][contract].get(pd.Timestamp(day), np.nan) > 0)


# ---------------------------------------------------------------- the books of account
def tidy(x):
    """Percents are kept to 1e-12, far below TOLERANCE; a negative zero is a zero."""
    return round(float(x), 12) + 0.0


def add_up(positions, trades=()):
    """{part: sum} of position and trade rows, in the rows' own units. A settled name's 5% is a cost, and what a missing
    funding day is charged is funding (§9)."""
    out = dict.fromkeys(PARTS, 0.0)
    for row in positions:
        if row["contract"] == ls.BTC:
            out["btc"] += row["price_pct"]
        else:
            out["btc"] += row["btc_pct"]
            out[f"{row['side']}_group"] += row["group_pct"]
            out[f"{row['side']}_pick"] += row["pick_pct"]
        out["funding"] += row["funding_pct"] + row["missing_pct"]
        out["costs"] += row["settled_pct"]
    for row in trades:
        out["costs"] -= row["cost_pct"]
    return out


def nav_row(last, meta, positions, trades, base):
    """One day's row of the index: meta (META), and the numbers from that day's rows.

    last    the row before it; a row of another epoch, or None, starts this one at 100
    base    {week: index at its entry close}, which gains the week that opens on this day
    """
    start = last is None or last["epoch"] != meta["epoch"]
    index, peak = (100.0, 100.0) if start else (last["index"], last["peak"])
    parts = dict.fromkeys(PARTS, 0.0)

    def book(rows, filled):
        for week in {row["week"] for row in (*rows, *filled)}:
            if rows and week not in base:
                continue  # it opens at this close: its rows hold the entry prices and have earned nothing
            got = add_up([r for r in rows if r["week"] == week], [r for r in filled if r["week"] == week])
            for part in PARTS:
                parts[part] += got[part] * base[week] / 100
    book(positions, ())
    if meta["week"] and meta["week"] not in base:
        base[meta["week"]] = tidy(index + sum(parts.values()))
    book((), trades)
    parts = {part: tidy(value) for part, value in parts.items()}
    total = tidy(sum(parts.values()))
    index = tidy(index + total)
    peak = max(peak, index)
    return {**meta, "index": index, **parts, "total": total, "peak": peak, "drawdown_pct": tidy(100 * (1 - index / peak)),
            "base": base[meta["week"]] if meta["week"] else None}


META = ("epoch", "date", "week", "rule", "status", "event", "config_epoch")


class Desk:
    """What is booked: the rows of desk_trades.csv, desk_positions.csv and desk_nav.csv, and the next days' bookings.

    weeks is {Monday: Targets}. The index is the record of which days are booked: trades and positions dated after its
    last row come from a run that was cut off, and are booked again.
    """

    def __init__(self, weeks, trades=(), positions=(), nav=()):
        self.weeks, self.nav = dict(weeks), list(nav)
        end = self.nav[-1]["date"] if self.nav else ""
        self.trades = [row for row in trades if row["date"] <= end]
        self.positions = [row for row in positions if row["date"] <= end]
        self.base = {row["week"]: row["base"] for row in self.nav if row["week"]}
        self.config_epoch = self.nav[-1]["config_epoch"] if self.nav else 0  # the highest one seen so far

    # ---- what is there
    @property
    def last(self):
        return self.nav[-1] if self.nav else None

    def open(self):
        """The Targets held after the last booked close, or None."""
        return self.weeks[self.last["week"]] if self.nav and self.last["week"] else None

    def owner(self):
        """The newest Targets of the epoch booked last: the held ones, or those the record is of while nothing is held."""
        return next((t for _, t in sorted(self.weeks.items(), reverse=True)
                     if t.epoch == self.last["epoch"] and t.entry <= self.last["date"]), None) if self.nav else None

    def rows(self, week, date=None):
        return [r for r in self.positions if r["week"] == week and date in (None, r["date"])]

    def stop(self):
        """The row at which the brake or a look stopped the desk, or None."""
        return next((r for r in reversed(self.nav) if any(stops(e) for e in r["event"].split())), None)

    def held_back(self, config_epoch):
        """Whether a stop bars targets of that config epoch. Only an epoch above the one ops/desk.json had when the stop was
        booked gets past one, and only a pull request can bring that; a new rule does not (§17). An epoch that was raised
        before the stop, as for a smaller size, was raised by someone who did not know of it."""
        stop = self.stop()
        return stop is not None and config_epoch <= stop["config_epoch"]

    def arriving(self, day):
        """The Targets entered at that day's close, or None."""
        got = self.weeks.get(shift(day, -1))
        return None if got is None or self.held_back(got.config["epoch"]) else got

    def results(self, epoch):
        """The weeks an epoch entered, oldest first: week, pct (percent of the book at its entry), done, and its parts.
        A week's costs are those of getting into it, and of the final exit when nothing followed it (§9)."""
        out = []
        for week in dict.fromkeys(row["week"] for row in self.nav if row["epoch"] == epoch and row["week"]):
            parts = add_up(self.rows(week), [r for r in self.trades if r["week"] == week])
            out.append({"week": week, "pct": tidy(sum(parts.values())), "done": self.last["week"] != week, "parts": parts})
        return out

    def needs(self):
        """The contracts that rows can still be booked or changed on: the lists of the weeks whose exit is not past or less
        than REFUND_DAYS past. They have to be loaded whatever the class lists say by now."""
        first = shift(self.last["date"], -REFUND_DAYS - 1) if self.nav else ""
        return {c for targets in self.weeks.values() if targets.exit >= first for c in targets.beta.index}

    # ---- booking
    def advance(self, bars, now, idle, done="", config_epoch=None):
        """Book every closed day that is on file, oldest first. Returns what the next day still waits for, or None.

        idle(day)      the status of a desk that enters nothing on that Tuesday: missed, flat or off
        done           ls_core.appended(): the last day that panel_append is through with
        config_epoch   the epoch in ops/desk.json, or None when the file cannot be used
        No day is booked on a missing BTC close. Once a later one is on file, the day stays without a row and its moves are
        in the next row; a day with trades to book takes the last BTC close. For the rest see _waits.
        """
        self.config_epoch = max(self.config_epoch, config_epoch or 0)
        if not self.weeks:
            return None
        traded, views, today = ls.traded(bars), {}, f"{now:%Y-%m-%d}"
        day = shift(self.last["date"], 1) if self.nav else self.weeks[min(self.weeks)].entry
        while day < today:
            old, new = self.open(), self.arriving(day)
            if old or new:
                for targets in (old, new):
                    if targets and targets.week not in views:
                        views[targets.week] = View(bars, traded, targets, self.rows(targets.week))
                switch = new or weekday(day) == 1 or self.held_back(old.config["epoch"])
                btc = bars.btc_close.loc[pd.Timestamp(day):].notna()
                if not btc.any():
                    return f"BTC has no close of {day} on file"
                if not btc.iloc[0] and not switch:
                    day = shift(day, 1)
                    continue
                wait = self._waits(bars, day, old, new, views, now, done)
                if wait:
                    return wait
            self._book(day, old, new, views, idle)
            day = shift(day, 1)
        return None

    def _waits(self, bars, day, old, new, views, now, done):
        """What the booking of that day waits for, in words, or None.

        the day         for GRACE_HOURS after its close until the panel has it, or all that will ever come of it. After that
                        the book is marked when its own names have a close
        a close         of a name in the book: until ls_core.day_on_file says that a name without one did not trade. Then the
                        last price is carried, and after the third such day the name has left as settled
        a funding       GRACE_HOURS; then it is charged, and replaced when it comes
        an entry        until each entering name has its close of the day, or the next day is on file as well: panel_append
                        asks for a missing day once more with the next. Only then is a name entered at an older close, as
                        ls_core does with one that did not trade on the entry day
        """
        early, on_file = now < midnight(shift(day, 1)) + timedelta(hours=ls.GRACE_HOURS), ls.day_on_file(bars, day, now, done)
        closes, unpaid, entering = set(), set(), set()
        if old:
            view = views[old.week]
            closes = {old.symbol(c) for c in self._inside(old) if not (c == ls.BTC or view.has_close(c, day))}
            unpaid = {old.symbol(c) for c in self._inside(old) if view.rate(c, day) is None}
        if new:
            entering = {new.symbol(c) for c in new.w.index if not views[new.week].has_close(c, day)}
        lacks = (set() if on_file else closes) | (unpaid if early else set())
        if lacks:
            return f"not on file yet for {day}: {', '.join(sorted(lacks))}"
        if early and not on_file:
            return f"the daily bars of {day} are still being stored"
        if entering and not ls.day_on_file(bars, shift(day, 1), now, done):
            return f"no close of {day} on file for {', '.join(sorted(entering))}, and it is the entry price"
        return None

    def _inside(self, targets):
        """The contracts of a week that have not left as settled, the hedge last."""
        gone = {r["contract"] for r in self.rows(targets.week) if r["settled_pct"]}
        return [c for c in targets.w.index if c not in gone] + [ls.BTC] * (targets.h != 0)

    def _book(self, day, old, new, views, idle):
        last, marks, fills = self.last, [], []
        stopped = old is not None and self.held_back(old.config["epoch"])
        if old:
            marks, fills = self._mark(old, views[old.week], day)
        same = new is not None and (last is None or last["epoch"] == new.epoch)
        if last is not None and (old or new is None or same):  # the epoch that was open, for the last time if it changes
            week, status = last["week"], last["status"]
            if new and same:
                week, status = new.week, "running"
                index = last["index"] + (sum(add_up(marks).values()) * self.base[old.week] / 100 if old else 0.0)
                fills += self._trade(day, new, old, views, index)
                marks += self._enter(new, views[new.week], day)
            elif old and (stopped or weekday(day) == 1):
                week, status = "", "stopped" if stopped else "closed" if new else idle(day)
                fills += self._trade(day, None, old, views, self.base[old.week])
            elif weekday(day) == 1:
                status = "stopped" if last["status"] == "stopped" else idle(day)
            self._close(last["epoch"], day, week, last["rule"], status, marks, fills, old or new)
        if new and not same or last is None:
            fills, marks = self._trade(day, new, None, views, 100.0), self._enter(new, views[new.week], day)
            self._close(new.epoch, day, new.week, new.rule, "running", marks, fills, new)

    def _close(self, epoch, day, week, rule, status, marks, fills, held):
        """Book one day's rows and its row of the index, then look at the brake and, when a week ended, at the record."""
        before, barred = self.last, held is not None and self.held_back(held.config["epoch"])
        self.positions += marks
        self.trades += fills
        self.config_epoch = max(self.config_epoch, held.config["epoch"] if held else 0)
        meta = {"epoch": epoch, "date": day, "week": week, "rule": rule, "status": status, "event": "",
                "config_epoch": self.config_epoch}
        self.nav.append(nav_row(before, meta, marks, fills, self.base))
        if held is None or barred:
            return
        events = ["brake"] if brake_hit(self.last["drawdown_pct"], held.config["brake_pct"]) else []
        if before is not None and before["epoch"] == epoch and before["week"] not in ("", week):
            got = live_record([r["pct"] for r in self.results(epoch) if r["done"]])
            verdict = look(got["weeks"], got["mean_pct"], got["t"])
            events += [f"look{got['weeks']}_{verdict}"] if verdict else []
        self.last["event"] = " ".join(events)

    def _mark(self, targets, view, day):
        """(position rows, rows of names that left as settled) of the open week for the days since the last row."""
        got, covered = None, shift(self.last["date"], 1)
        while covered <= day:
            one = ls.mark(view.bars, covered, targets.entry, targets.w, targets.h, targets.beta)
            got = one if got is None else {part: got[part] + one[part] for part in got}
            covered = shift(covered, 1)
        before = {r["contract"]: r for r in self.rows(targets.week)}  # the newest row of each
        marks, left = [], []
        for c in self._inside(targets):
            mark, seen = view.price(c, day)
            settled = -ls.SETTLE_CHARGE * abs(targets.w[c]) if got["settled"][c] else 0.0
            times = mark / before[c]["mark"]
            flags = []
            if seen < day:
                flags.append("no close that day, the last one is carried")
            jumped = any(name == c and before[c]["date"] < on <= day for name, on in view.jumped)
            if max(times, 1 / times) > BIG_MOVE or jumped:
                flags.append(f"moved {max(times, 1 / times):.1f} times in a day, check the contract")
            if settled:
                flags.append("stopped trading, left at its last traded close")
                size = targets.w[c] * before[c]["mark"] / before[c]["entry"]
                left.append(self._fill(targets, day, "settled", c, size, 0.0, 0.0, mark, seen))
            marks.append({**before[c], "date": day, "mark": mark, "mark_date": seen,
                          **{f"{part}_pct": tidy(got[part][c]) for part in ("price", "btc", "group", "pick", "funding")},
                          "missing_pct": tidy(got["charges"][c] - settled), "settled_pct": tidy(settled),
                          "funding_rate": view.rate(c, day), "unfunded": int(got["unfunded"][c]), "flags": "; ".join(flags)})
        return marks, left

    def _enter(self, targets, view, day):
        """The rows of the entry close: each name at its price there, with nothing earned yet."""
        out = []
        for c, size in [*targets.w.items(), *([(ls.BTC, targets.h)] if targets.h else [])]:
            price, seen = view.price(c, day)
            out.append({"epoch": targets.epoch, "week": targets.week, "date": day, "symbol": targets.symbol(c), "contract": c,
                        "side": "long" if size > 0 else "short", "weight_pct": float(size), "entry": price, "mark": price,
                        "mark_date": seen, **dict.fromkeys(("price_pct", "btc_pct", "group_pct", "pick_pct", "funding_pct",
                                                            "missing_pct", "settled_pct"), 0.0),
                        "funding_rate": view.rate(c, day), "unfunded": 0,
                        "flags": "" if seen == day else "no close on the entry day, the last one is carried"})
        return out

    def _trade(self, day, new, old, views, index):
        """The fills of one close: from the old book as it has drifted to the new one, either of them None.

        index is the index of that close before costs. The old book's weights are percents of an older base and are
        restated in the new one's, so that a name held at the same size costs nothing.
        """
        w_old, h_old, w_new, h_new = pd.Series(dtype=float), 0.0, pd.Series(dtype=float), 0.0
        if old:
            w_old, h_old = ls.drifted(views[old.week].bars, day, old.entry, old.w, old.h)
            w_old, h_old = w_old * self.base[old.week] / index, h_old * self.base[old.week] / index
        if new:
            w_new, h_new = new.w, new.h
        targets = new or old
        adv = new.adv if new else pd.Series(dtype=float)  # frozen with the list, for its own names
        rest = [c for c in w_old.index if c not in adv.index]
        if rest:
            adv = pd.concat([adv, views[old.week].volume(rest, day)])
        cost, out = ls.trade_cost(w_new, h_new, w_old, h_old, adv), []
        for c, paid in cost.items():
            was, to = (h_old, h_new) if c == ls.BTC else (w_old.get(c, 0.0), w_new.get(c, 0.0))
            if was == to:
                continue
            owner = new if new and (c == ls.BTC or c in new.held) else old
            kind = "exit" if new is None else "rebalance" if old else "entry"
            out.append(self._fill(targets, day, kind, c, was, to, paid, *views[owner.week].price(c, day), owner.symbol(c)))
        return out

    @staticmethod
    def _fill(targets, day, kind, contract, was, to, paid, price, seen, symbol=None):
        return {"epoch": targets.epoch, "week": targets.week, "date": day, "kind": kind,
                "symbol": symbol or targets.symbol(contract), "contract": contract, "action": "buy" if to > was else "sell",
                "from_pct": tidy(was), "to_pct": tidy(to), "price": price, "price_date": seen,
                "rate_bps": tidy(1e4 * paid / abs(to - was)), "cost_pct": tidy(paid)}

    def refund(self, bars, now):
        """Replace the charge of a missing funding day by the real funding once it is on file, while the week is open and
        for REFUND_DAYS after its exit. The index is added up again from there. Returns what was replaced, in words.

        A name whose own funding is still missing keeps its charge, at that day's median (§9). That too can change once
        the others' funding is in: with none of that day on file it was the last earlier day's (ls_core.mark)."""
        done, traded = [], None
        for week in dict.fromkeys(r["week"] for r in self.positions if r["unfunded"]):
            targets, rows = self.weeks[week], self.rows(week)
            if self.last["week"] != week and now >= midnight(shift(rows[-1]["date"], 1 + REFUND_DAYS)):
                continue
            traded = ls.traded(bars) if traded is None else traded
            view = View(bars, traded, targets, rows)
            days = list(dict.fromkeys(r["date"] for r in rows))
            for before, day in zip(days, days[1:]):
                short = [r for r in rows if r["date"] == day and r["unfunded"]]
                if not short:
                    continue
                got, covered = [], shift(before, 1)
                while covered <= day:
                    got.append(ls.mark(view.bars, covered, targets.entry, targets.w, targets.h, targets.beta))
                    covered = shift(covered, 1)
                for row in short:
                    c = row["contract"]
                    still = int(sum(one["unfunded"][c] for one in got))
                    charged = tidy(sum(one["charges"][c] for one in got) - row["settled_pct"])
                    if still < row["unfunded"] or charged != row["missing_pct"]:
                        row.update(funding_pct=tidy(sum(one["funding"][c] for one in got)), unfunded=still,
                                   missing_pct=charged, funding_rate=view.rate(c, day))
                        done.append(f"{row['symbol']} {day}")
        if done:
            self.nav, self.base = self.added_up()
        return done

    def added_up(self):
        """(rows of the index, bases), worked out again from the booked trades and positions. Week, status and events are
        what was recorded: a stop is never taken back."""
        by_day, base, out = {}, {}, []
        for at, rows in enumerate((self.positions, self.trades)):
            for row in rows:
                by_day.setdefault((row["epoch"], row["date"]), ([], []))[at].append(row)
        for row in self.nav:
            meta = {k: row[k] for k in META}
            out.append(nav_row(out[-1] if out else None, meta, *by_day.pop((row["epoch"], row["date"]), ((), ())), base))
        if by_day:
            raise ValueError(f"rows are booked on {sorted(by_day)[0][1]}, a day the index does not have")
        return out, base

    def problems(self):
        """Where parts, positions and index disagree by more than TOLERANCE, in words. An empty list: they add up.

        Three sums that share no step: the index and its parts against trades and positions added up again; each
        position's price result against its weight and its two booked prices; and that result against its three parts.
        Before them, that each day has a row for every name then held, at its frozen weight.
        """
        out = []
        try:
            again, _ = self.added_up()
        except (KeyError, ValueError) as exc:
            return [f"the rows do not fit together: {exc}"]
        for have, want in zip(self.nav, again):
            for field in (*PARTS, "total", "index", "peak", "drawdown_pct"):
                if not abs(have[field] - want[field]) <= TOLERANCE:
                    out.append(f"{have['date']}: {field} is {have[field]:.7f}, and its rows add up to {want[field]:.7f}")
        by_day, left, sums = {}, set(), {}
        for row in self.positions:
            by_day.setdefault((row["week"], row["date"]), []).append(row)
        for (week, date), rows in by_day.items():
            targets = self.weeks[week]
            frozen = {**targets.w, **({ls.BTC: targets.h} if targets.h else {})}
            want = {c for c in frozen if (week, c) not in left}
            if len(rows) != len(want) or {r["contract"] for r in rows} != want:
                out.append(f"{date}: there are rows for {len(rows)} positions, and {len(want)} are held")
            out += [f"{date} {r['symbol']}: its weight is not the frozen one" for r in rows
                    if not abs(r["weight_pct"] - frozen.get(r["contract"], np.inf)) <= TOLERANCE]
            left |= {(week, r["contract"]) for r in rows if r["settled_pct"]}
        for row in self.positions:
            key = (row["week"], row["contract"])
            sums[key] = sums.get(key, 0.0) + row["price_pct"]
            for what, have, want in (
                    ("the price result since entry", sums[key], row["weight_pct"] * (row["mark"] / row["entry"] - 1)),
                    ("the sum of btc, group and pick", row["btc_pct"] + row["group_pct"] + row["pick_pct"], row["price_pct"])):
                if not abs(have - want) <= TOLERANCE:
                    out.append(f"{row['date']} {row['symbol']}: {what} is {have:.7f}, not {want:.7f}")
        return out


# ---------------------------------------------------------------- the brake and the live record
def stops(event):
    return event == "brake" or event.endswith("_stopped")


def brake_hit(drawdown_pct, brake_pct):
    """§17: at the brake counts, just above it does not."""
    return drawdown_pct >= brake_pct - 1e-9


def live_record(weekly):
    """§17's measure of the counted weeks, percent a week: t is the mean over its standard error."""
    n, got = len(weekly), np.asarray(weekly, dtype=float)
    spread = got.std(ddof=1) if n > 1 else 0.0
    return {"weeks": n, "mean_pct": float(got.mean()) if n else None,
            "mean_ex_best_pct": float((got.sum() - got.max()) / (n - 1)) if n > 1 else None,
            "t": float(got.mean() / (spread / np.sqrt(n))) if spread > 0 else None, "hit": float((got > 0).mean()) if n else None}


def look(weeks, mean, t):
    """What §17 says at this count of weeks: confirmed, stopped, or None between looks and when neither bar is met."""
    if weeks not in LOOKS:
        return None
    if t is not None and t >= LOOKS[weeks]:
        return "confirmed"
    return "stopped" if weeks >= STOP_FROM and mean <= 0 else None


# ---------------------------------------------------------------- what the page shows
WAITING = "No book yet. The first list is sized on Tuesday once Monday's bars and funding are in, and entered at that day's close, 24:00 UTC."
BETWEEN = "No book. The next list is sized on Tuesday once Monday's bars and funding are in, and entered at that day's close, 24:00 UTC."
HEADLINES = {"failed_history": "This rule failed its history test.", "not_proven": "This rule is not proven.",
             "on_trial": "This rule passed its history test and is on trial.",
             "confirmed": "This rule passed its live test."}  # of its history test, headline() says what there is to say
PERIODS = {"train": "to Jun 2024", "validation": "Jul 2024 to Dec 2025", "test": "2026"}  # the board's names and the page's


def headline(tag, verdict=None):
    """The sentence of a label. A live record does not turn a NOT PROVEN of the history test into a pass, so it stands there."""
    if tag == "confirmed" and verdict == "NOT PROVEN":
        return f"{HEADLINES[tag]} Its history test left it NOT PROVEN."
    return HEADLINES.get(tag)


def history(rule, board=None, record=None):
    """{periods, notes} of the rule's history test, percent of one side a week: from the board's key for ALT_LS, where the
    2026 figure comes with the two that qualify it, and from the score record for an LS2 book."""
    if rule == ALT_LS:
        got = ((board or {}).get("history") or {}).get("periods") or {}
        periods = [{"name": name, "weeks": got[key].get("weeks"), "mean_pct": figure(got[key]["spread_mean"], 100),
                    "t": figure(got[key].get("spread_t"))}
                   for key, name in PERIODS.items() if got.get(key, {}).get("spread_mean") is not None]
        test, notes = got.get("test") or {}, []
        without = _without_best(test)
        if without is not None:
            notes.append(f"2026 is {without * 100:+.2f}% a week without its best week")
        if test.get("spread_raw_mean") is not None:
            notes.append(f"2026 is {test['spread_raw_mean'] * 100:+.2f}% a week without the funding filter")
        return {"periods": periods, "notes": notes}
    books = (record or {}).get("books") or []
    books = books if isinstance(books, list) else [{"id": name, **book} for name, book in books.items()]
    mine = next((book for book in books if rule in BOOKS and book.get("id") == BOOKS[rule]), {})
    return {"periods": [{"name": p.get("name"), "weeks": p.get("weeks"), "mean_pct": figure(p.get("mean_pct")),
                         "t": figure(p.get("t"))} for p in mine.get("periods") or []], "notes": []}


def _without_best(period):
    """The mean of a board period without its best week. The board counts a week with only one side in weeks but not in the
    mean, so the number behind the mean is the largest one that makes the hit rate a whole number of weeks."""
    mean, best, hit, weeks = (period.get(k) for k in ("spread_mean", "best_week", "spread_hit", "weeks"))
    if None in (mean, best, hit, weeks):
        return None
    n = next((n for n in range(int(weeks), 1, -1) if abs(hit * n - round(hit * n)) < 1e-9), None)
    return None if n is None else (mean * n - best) / (n - 1)


def figure(x, times=1.0):
    """A number for the page, or None where there is none: a missing value is never a 0."""
    return None if x is None or not np.isfinite(x) else round(float(x) * times, 6) + 0.0


def stress(held):
    """What the open book would make at once, in percent of it. held: rows with symbol, size (percent now) and gamma. BTC
    does not move in any of them, so the hedge earns nothing."""
    if not held:
        return []
    shorts = [p for p in held if p["size"] < 0]
    out = []
    if shorts:
        most = min(shorts, key=lambda p: p["size"])
        out += [{"name": "Largest short rises 800%", "who": most["symbol"], "pct": figure(most["size"] * 8)},
                {"name": "Every short rises 50%, longs and BTC flat", "who": None,
                 "pct": figure(sum(p["size"] for p in shorts) * 0.5)}]
    tilt = sum(p["size"] * p["gamma"] for p in held)
    return out + [{"name": f"Alts {'rise' if move > 0 else 'fall'} 20%, BTC flat", "who": None, "pct": figure(tilt * move)}
                  for move in (0.20, -0.20)]


def normal_week(bars, sizes, hedge_size, week, day):
    """The standard deviation of the last 90 days' returns on the weights of now, times the root of 7; None below 60 days.
    sizes is {contract: percent of the book now}. A day without a price is a day without a move."""
    columns = [c if c in bars.close.columns else ls.contract(bars, c, week) for c in sizes]
    if not columns or None in columns:
        return None
    day = pd.Timestamp(day)
    close = bars.close[columns].assign(**{ls.BTC: bars.btc_close}).loc[day - pd.Timedelta(days=ls.WINDOW):day].ffill()
    moves = (close / close.shift(1) - 1).iloc[1:].fillna(0.0).to_numpy() @ np.array([*sizes.values(), hedge_size])
    return figure(moves.std(ddof=1), np.sqrt(ls.WEEK)) if len(moves) >= 60 else None


def price(x):
    return float(f"{x:.8g}")


def page(desk, bars, now, rule, verdict=None, config=None, past=None, notes=()):
    """The key desk of dashboard/data.json: what is held, what it did and what comes next. No dollar amount is in it.

    rule, verdict   choose_rule()'s answer for now, and verdicts() or None
    config          ops/desk.json, or None when it cannot be used
    past            history() of the rule shown, as a function of the rule

    rule, label, headline, history, epoch, live, nav and weeks speak of one record: the held book's, or that of the epoch
    booked last while none is held. planned is the list that comes next, and names its own rule, label and epoch, because
    after a missed week that can be another one's. Flat for good, with both books failed, the key names no rule at the top,
    and live still says whose record it counts.
    """
    last, held = desk.last, desk.open()
    newest = max((t.config["epoch"] for t in desk.weeks.values()), default=1)
    stop = desk.stop() if desk.held_back(config["epoch"] if config else newest) else None
    coming = None if stop else _coming(desk)
    shown, owner = held or coming, desk.owner() or coming
    none = last is not None and not shown and not stop and config is not None and rule is None  # §15: both books failed
    show = None if none else owner.rule if owner else rule
    epoch = last["epoch"] if last else coming.epoch if coming else config["epoch"] if config else newest
    nav, weeks = [row for row in desk.nav if row["epoch"] == epoch], desk.results(epoch)
    idle = [row for row in nav if weekday(row["date"]) == 1 and not row["week"] and row["status"] in ("missed", "flat", "off")]
    live = live_record([w["pct"] for w in weeks if w["done"]])
    crossed = next((e for row in nav for e in row["event"].split() if e.endswith("_confirmed")), None)
    judged = owner.verdict if owner else (verdict or {}).get(BOOKS.get(show))
    tag = label(show, judged, crossed is not None)
    status, text = _status(stop, held, coming, config, rule, verdict, last)
    week = shown.week if shown else shift(idle[-1]["date"], -1) if idle and status != "waiting" else None

    rows = [r for r in desk.rows(held.week, last["date"]) if not r["settled_pct"]] if held else []
    scale = desk.base[held.week] / last["index"] if held else None  # percents of the book at entry to percents of it now
    sizes = {r["contract"]: r["weight_pct"] * r["mark"] / r["entry"] * scale for r in rows}
    hedge_size = sizes.pop(ls.BTC, 0.0)
    coins = [r for r in rows if r["contract"] != ls.BTC]
    leaving = shift(last["date"], 1) if stop and held else None
    ends = f"{say_day(leaving)} close: the desk is stopped" if leaving else (
        f"{say_day(held.exit)} close unless Monday's list keeps it" if held else None)

    began = last["index"] - last["total"] if last else None  # the index at the close before
    open_week = next((w for w in weeks if not w["done"]), None)
    split = {"day": _split(last, 100 / began if last else 1.0),
             "week": _split({**open_week["parts"], "total": open_week["pct"]} if open_week else None),
             "start": _split({part: sum(row[part] for row in nav) for part in (*PARTS, "total")} if nav else None)}
    return {
        "schema": 1, "as_of": last["date"] if last else None, "written_at": f"{now:%Y-%m-%dT%H:%M:%SZ}",
        "status": status, "status_text": text, "epoch": epoch, "rule": show, "week": week,
        "entry_date": shown.entry if shown else None, "exit_date": leaving or (shown.exit if shown else None),
        "label": tag, "headline": headline(tag, judged),
        "history": past(show) if past else {"periods": [], "notes": []},
        "book": {"index": figure(last["index"]) if last else None,
                 **{f"{name}_pct": part["total"] for name, part in split.items()},
                 "drawdown_pct": figure(last["drawdown_pct"]) if last else None,
                 "brake_pct": (held.config if held else config or {}).get("brake_pct")},
        "exposure": {"long_pct": figure(sum(v for v in sizes.values() if v > 0)) if last else None,
                     "short_pct": figure(-sum(v for v in sizes.values() if v < 0)) if last else None,
                     "btc_hedge_pct": figure(hedge_size) if last else None},
        "normal_week_pct": normal_week(bars, sizes, hedge_size, held.week, last["date"]) if sizes else None,
        "positions": [_position(desk, held, bars, r, ends) for r in coins],
        "planned": {**_planned(held, coming, leaving, sizes, hedge_size), **_whose(coming, crossed is not None, epoch)},
        "attribution": split,
        "stress": stress([{"symbol": held.symbol(c), "size": v, "gamma": held.held[c]["gamma"]} for c, v in sizes.items()]),
        "live": {"rule": last["rule"] if last else None, "epoch": last["epoch"] if last else None,
                 "weeks": live["weeks"], "missed": sum(row["status"] == "missed" for row in idle),
                 **{k: figure(live[k]) for k in ("mean_pct", "mean_ex_best_pct", "t", "hit")},
                 "next_look": next(({"week": n, "bar": bar} for n, bar in LOOKS.items() if n > live["weeks"]), None),
                 "stopped": stop["date"] if stop else None},
        "alerts": {"week": held.week if held else None, "index_last_close": figure(last["index"]) if last else None,
                   "peak_index": figure(last["peak"]) if last else None,
                   "legs": [{"symbol": r["symbol"], "side": r["side"], "weight_pct": figure(abs(r["weight_pct"])),
                             "entry": price(r["entry"])} for r in coins]},
        "nav": {"date": [row["date"] for row in nav], "index": [figure(row["index"]) for row in nav]},
        "weeks": _week_list(weeks, idle),
        "notes": [*notes, *_remarks(desk, held, coming, live, crossed, tag, stop, config, rule)]}


def _coming(desk):
    """The newest frozen Targets that are not entered yet, or None."""
    after = desk.last["date"] if desk.nav else ""
    return next((t for _, t in sorted(desk.weeks.items(), reverse=True)
                 if t.entry > after and not desk.held_back(t.config["epoch"])), None)


def _status(stop, held, coming, config, rule, verdict, last):
    """(status, its sentence)."""
    if stop:
        look_at = next((e[4:].split("_")[0] for e in stop["event"].split() if e.endswith("_stopped")), None)
        why = (f"the book was {stop['drawdown_pct']:.1f}% below its peak" if "brake" in stop["event"].split()
               else f"its mean over {look_at} live weeks was not above 0")
        going = f" Everything leaves at the {say_day(shift(last['date'], 1))} close." if held else ""
        return "stopped", f"Stopped on {say_day(stop['date'])}: {why}.{going} Only you can restart it."
    if held:
        return "running", (f"The list of {say_day(held.week)}, held from the {say_day(held.entry)} close to the "
                           f"{say_day(held.exit)} close.")
    if coming:
        return "waiting", f"The list of {say_day(coming.week)} is sized. It is entered at the {say_day(coming.entry)} close."
    if config and not config["enabled"]:
        return "flat", "Flat: the desk is switched off in ops/desk.json."
    if config and rule is None:
        return ("flat", "Flat: both LS2 books failed their history test.") if verdict else (
            "waiting", "No book yet: the desk holds nothing until LS2 has a verdict.")
    if last and last["status"] == "missed":
        return "missed", "No book this week: the list was not ready before the close."
    return "waiting", BETWEEN if last else WAITING


def _remarks(desk, held, coming, live, crossed, tag, stop, config, rule):
    """What a reader of the page has to be told besides the numbers."""
    out, booked = [], desk.last
    for targets in (t for t in (held, coming) if t and t.got.get("lost")):
        lost = targets.got["lost"]
        out.append(f"{len(lost)} coin{'s' if len(lost) > 1 else ''} could not be on the list of {say_day(targets.week)}, because "
                   f"daily bars are missing on file: {some(lost)}.")
    for r in desk.rows(held.week) if held else ():
        if r["settled_pct"]:
            out.append(f"{r['symbol']} stopped trading and left on {say_day(r['date'])} at its last traded close, charged "
                       f"{ls.SETTLE_CHARGE:.0%} of its weight.")
        elif r["contract"] == ls.BTC and r["date"] == desk.last["date"] and (r["flags"] or r["unfunded"]):
            out.append(f"The BTC hedge of {say_day(r['date'])}: "
                       f"{r['flags'] or 'its funding was missing, charged at the median'}.")
    if coming and held and coming.epoch != held.epoch:
        out.append(f"A new epoch opens at the {say_day(coming.entry)} close: the book held now leaves in full, and the index "
                   "starts again at 100.")
    elif coming and booked and not held and coming.epoch != booked["epoch"]:
        out.append(f"A new epoch opens at the {say_day(coming.entry)} close, and the index starts again at 100. Until then the "
                   f"record here is that of the epoch before{', under another rule' if coming.rule != booked['rule'] else ''}.")
    elif booked and not coming and not stop and rule and rule != booked["rule"] and config["enabled"]:
        out.append("The next list is made by another rule than the one on record here, and opens a new epoch at 100.")
    if crossed and tag == "failed_history":
        out.append(f"The live record crossed its bar at week {crossed[4:].split('_')[0]}. The label stays: this rule has "
                   "already failed its history test.")
    if stop:
        out.append(f"It starts again with an epoch of {stop['config_epoch'] + 1} or more in ops/desk.json.")
    elif config and not config["enabled"] and (held or coming):
        out.append("The desk is switched off in ops/desk.json, so no new list is taken. What is held or sized already runs to "
                   "its exit.")
    if live["weeks"] >= max(LOOKS) and not crossed and not stop:
        out.append(f"{max(LOOKS)} weeks are in and neither bar was met: the label stays, and the owner decides.")
    return out


def _week_list(weeks, idle):
    """Every Monday of the epoch, oldest first: its result and whether it is closed, open, or why there was none."""
    out = [{"week": w["week"], "pct": figure(w["pct"]), "status": "closed" if w["done"] else "open"} for w in weeks]
    out += [{"week": shift(row["date"], -1), "pct": None, "status": {"off": "switched off"}.get(row["status"], row["status"])}
            for row in idle]
    return sorted(out, key=lambda w: w["week"])


def _split(parts, times=1.0):
    """An attribution block: every part, None where there is nothing to split."""
    return {part: figure(parts[part], times) if parts else None for part in (*PARTS, "total")}


def _position(desk, held, bars, row, ends):
    """One open position: weight at entry, price now, and its result after funding and what it cost to get into."""
    c = row["contract"]
    mine = [r for r in desk.rows(held.week) if r["contract"] == c]
    paid = sum(r["cost_pct"] for r in desk.trades if r["week"] == held.week and r["contract"] == c)
    flags, short = [f for f in row["flags"].split("; ") if f], sum(r["unfunded"] for r in mine)
    if short:
        flags.append(f"funding missing on {short} day{'s' if short > 1 else ''}, charged at the median")
    column = c if c in bars.close.columns else ls.contract(bars, c, held.week)
    now = bars.close[column].get(pd.Timestamp(held.entry), np.nan) if column else np.nan
    if abs(now / row["entry"] - 1) > PRICE_GAP:
        flags.append(f"booked at {price(row['entry'])}, the panel now has {price(now)} for that close")
    return {"symbol": row["symbol"], "side": row["side"], "weight_pct": figure(abs(row["weight_pct"])),
            "entry": price(row["entry"]), "mark": price(row["mark"]), "mark_date": row["mark_date"],
            "moved_pct": figure(row["mark"] / row["entry"] - 1, 100),
            "pnl_pct": figure(sum(r[k] for r in mine for k in ("price_pct", "funding_pct", "missing_pct", "settled_pct")) - paid),
            "funding_bps_day": figure(row["funding_rate"], 1e4), "funding_estimated": row["unfunded"] > 0,
            "reason": held.held[c]["reason"], "exit_text": ends, "flags": flags}


def _whose(coming, confirmed, epoch):
    """Whose list planned shows, next to whose record the rest of the key is: None while no list is frozen."""
    if not coming:
        return {"week": None, "rule": None, "label": None, "epoch": None}
    return {"week": coming.week, "rule": coming.rule, "epoch": coming.epoch,
            "label": label(coming.rule, coming.verdict, confirmed and coming.epoch == epoch)}


def _planned(held, coming, leaving, sizes, hedge_size):
    """The paper trades already fixed: from the freeze until the entry is booked, or the way out after a stop."""
    dropped, lost = ([{"symbol": p["symbol"], "reason": p["reason"]} for p in (coming or held).got.get(k, [])]
                     if coming or held else [] for k in ("dropped", "lost"))
    if not coming and not leaving:
        return {"for_close": None, "trades": [], "dropped": dropped, "lost": lost}
    was = {**{held.symbol(c): v for c, v in sizes.items()}, ls.BTC: hedge_size} if held else {}
    to = {**{coming.symbol(c): v for c, v in coming.w.items()}, ls.BTC: coming.h} if coming else {}
    # at a new epoch the old book leaves in full and the new one is entered from nothing, on an account of its own
    steps = [(was, {}), ({}, to)] if held and coming and coming.epoch != held.epoch else [(was, to)]
    trades = [{"action": "buy" if b.get(s, 0.0) > a.get(s, 0.0) else "sell", "symbol": s, "from_pct": figure(a.get(s, 0.0)),
               "to_pct": figure(b.get(s, 0.0))}
              for a, b in steps for s in dict.fromkeys([*a, *b]) if b.get(s, 0.0) != a.get(s, 0.0)]
    return {"for_close": coming.entry if coming else leaving, "trades": trades, "dropped": dropped, "lost": lost}
