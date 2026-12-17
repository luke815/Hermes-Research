"""Keep the Binance rows of data/universe.csv current: retire settled perps, add new coin perps, never drop a name.

Why (2026-12-17 review): data/universe.csv and data/binance_span.csv were built once, about 2026-11-02, from the last
archive file of each name. Binance goes on printing flat zero-volume bars for a settled contract (BNXUSDT settled
2025-03-17 and still gets a bar a day), so a settled name looked live: on 2026-12-17 the exchange gave 142 of the
file's 923 names as settled and the file had 31 as delisted. Names listed or settled since were never noticed, and the
listing mask (regime_tester/pit.py) reads every date after 2026-11-02 as not listed.

Source: one call to Binance /fapi/v1/exchangeInfo (weight 1), which names every perp with its status, the day it was
listed (onboardDate) and, once it is set, the settlement time (deliveryDate). data/panel_xs is the second witness.

A name is retired (delisted 1) only when two things agree:
  - the exchange says it ended: a settled status with a settlement day already past, or the name is gone from a listing
    that is otherwise complete;
  - no bar traded since: data/panel_xs has zero-volume rows after the settlement day (3 of them for a name gone from
    the listing), or, when the file does not reach that far, Binance's own klines say so (at most MAX_CALLS calls).
Its delisting date is the last day it traded, which is not the date of its last flat bar. Anything else stays live and
is named: 'held' with the reason. A contract that is TRADING is never retired, whatever the panel says.

A symbol can be TRADING while the contract in our file is dead: Binance lists a new contract under an old symbol, also a
stock under a dead coin's. When the row is still live then (in the backlog, held, or after refused runs), panel_append
would join the two in one file. So a live row is also retired, at the old contract's last trade, when the exchange's
listing date is later than that trade, at most RELIST_DAYS days ago, and the trading did break off in between: a close
PRICE_BREAK times away, FLAT_ROWS days without volume, or, when the file just lacks the days before the listing, Binance's
klines that show no trade on one of them. A row the file lacks proves nothing by itself: the box has had such holes, and a
coin retired over one would not come back. A listing date that moved without such a break is named, not acted on. These
leave at once, before the backlog.

The run writes nothing and prints one REFUSED line (exit 3) when
  - the listing is not a full answer: wrong shape, a server clock more than a day off, under MIN_TRADING trading perps,
    BTCUSDT or ETHUSDT not trading, or more than MAX_ABSENT live names missing from it that traded in the last 3 days
    the panel has (counted from the day most files end on, so a panel that is behind still shows a short listing);
  - more than MAX_FRESH names would be retired that settled in the last FRESH_DAYS days or whose symbol names a new
    contract. After checking the names in the record, `--allow-retire N` with that exact number lets one run do it;
  - more than MAX_ADD names would be added.
A source that fails or comes back short therefore changes nothing.

Names that settled longer ago are the backlog of the freeze: at most BATCH names leave in one run, oldest first. Not
all at once, because alt_ls_board and internals read a day with under 0.8 times the usual number of closes as a partial
refresh, and 139 names leaving together would hold both on an old day for four days.

New names: a coin perp (contractType PERPETUAL, underlyingType COIN) trading for at least WAIT_DAYS days that the file
lacks is added with its listing date. listed_pull then pulls its price and funding and panel_append extends it; the
boards' own rules decide when it counts (365 closes for the long/short board), unchanged. The wait costs nothing
against that year, and without it the first pull would save fewer than the 5 funding days panel_xs_funding needs to
check a page, so the name's funding would never be extended. Perps on stocks, indices, currencies and commodities are
not added: the boards are crypto only, their filter is a fixed list of tickers, and a new stock is not on it. They are
in data/binance_listings.csv with every other perp.

A delisted name that trades again: the same contract (listed before its delisting date) goes back to live, a wrong
retirement put right. A new contract under an old symbol is named on every run (RELISTED) and not added: the owner
decides. One listed and traded before the first run that could see it has left its first day or days in the old file;
the line says how many. data/panel_xs is not edited here. The ones that need the owner are written to
ops/universe_relisted.json, and the scheduler's health check posts each of them once: a coin, which has left the live
universe, and any symbol whose old file holds days of the new contract. A stock under a dead coin's ticker with a clean
file needs nothing. A line goes once its cause is gone, or through DECIDED.

Writes data/universe.csv and data/binance_span.csv (the Binance rows only; the other venues' rows are kept as read),
a copy of both as they were in data/universe_history/ on a day names change, data/binance_listings.csv (every USDT
perp the exchange has listed since this script runs, with its dates and status), and results/<date>_binance_listing.json.

Usage: sh scripts/py scripts/universe_refresh.py [--dry-run] [--allow-retire N]
  --dry-run        ask and decide, print what would change; writes nothing
Exit 0: written, or nothing to change. 3: REFUSED, nothing written (post the line). 1: the record failed.
"""

import argparse
import csv
import json
import os
import re
import statistics
import sys
from datetime import date, datetime, timedelta, timezone

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import append_panel_xs as ap  # noqa: E402  (also puts the box's user site on the path, for pandas)
import data_guard  # noqa: E402
import rate_budget  # noqa: E402

import pandas as pd  # noqa: E402

from regime_tester.panel_long import PRICE_BREAK  # noqa: E402

URL = "https://fapi.binance.com/fapi/v1/exchangeInfo"
SPAN = os.path.join(ROOT, "data", "binance_span.csv")
LISTINGS = os.path.join(ROOT, "data", "binance_listings.csv")
HISTORY = os.path.join(ROOT, "data", "universe_history")
RELISTED_STATE = os.path.join(ROOT, "ops", "universe_relisted.json")  # box state, gitignored; the scheduler reads it

MIN_TRADING = 300  # USDT perps trading; 776 on 2026-12-17. Fewer is not a full answer
MAX_ABSENT = 3  # live names the listing may lack although they traded in the last 3 days the panel has
MAX_FRESH = 10  # names one run may retire that settled in the last FRESH_DAYS days; the most in one day so far is 6
FRESH_DAYS = 14
RELIST_DAYS = 90  # how far back a new contract under a live row's symbol is looked for. MDTUSDT was listed anew 2026-10-21
BATCH = 20  # names that may leave in one run, fresh and backlog together
MAX_ADD = 60
MAX_CALLS = 30  # kline calls to confirm names whose panel file does not reach past the settlement day
WAIT_DAYS = 7  # days listed before a name is added, so its first pull has enough funding days to be extended from
FLAT_ROWS = 3  # zero-volume rows that confirm the end of a name the listing no longer has
ENDED = ("SETTLING", "DELIVERING", "DELIVERED", "CLOSE")
NEVER = "2100-"  # a perp without a settlement date carries one in 2100
NAME = re.compile(r"^[^\s,\"'/\\.]{1,40}USDT$")
UNIVERSE_FIELDS = ["exchange", "symbol", "first_bar", "last_bar", "delisted", "delisting_date", "delisted_basis"]
LISTING_FIELDS = ["symbol", "contract_type", "underlying_type", "status", "onboard_date", "settle_date", "first_seen",
                  "last_seen"]
SHOW = 12  # names on a printed line; the record has all of them
# (symbol, listing date of the new contract): what the owner decided about a relisted symbol and why, so the health check
# stops naming it. Added through a pull request
DECIDED = {}


class Refused(Exception):
    """The run must not write anything."""


def _day(ms):
    return datetime.fromtimestamp(int(ms) / 1000, timezone.utc).strftime("%Y-%m-%d")


def _new(seen):
    return f"a new {'' if seen['underlying_type'] in ('', 'COIN') else seen['underlying_type'] + ' '}contract"


def _shift(day, days):
    return (date.fromisoformat(day) + timedelta(days=days)).isoformat()


# ---------------------------------------------------------------- the exchange's list
def parse_listing(body, now):
    """{symbol: {contract_type, underlying_type, status, onboard_date, settle_date}} for every USDT perp, or Refused."""
    try:
        info = json.loads(body)
        clock = datetime.fromtimestamp(int(info["serverTime"]) / 1000, timezone.utc)
        symbols = info["symbols"]
        if not isinstance(symbols, list):
            raise TypeError("symbols is not a list")
    except (ValueError, KeyError, TypeError, OverflowError, OSError) as exc:
        raise Refused(f"exchangeInfo is not a listing ({type(exc).__name__}: {exc})"[:160]) from None
    if abs((now - clock).total_seconds()) > 86_400:
        raise Refused(f"exchangeInfo's server time is {clock:%Y-%m-%d %H:%M}, more than a day from this box's clock")
    out = {}
    for row in symbols:
        try:
            if row["quoteAsset"] != "USDT" or "PERPETUAL" not in row["contractType"]:
                continue
            name = row["symbol"]
            if not NAME.match(name):  # it becomes a file name
                continue
            settle = _day(row["deliveryDate"])
            out[name] = {"contract_type": row["contractType"], "underlying_type": row.get("underlyingType") or "",
                         "status": row["status"], "onboard_date": _day(row["onboardDate"]),
                         "settle_date": "" if settle.startswith(NEVER) else settle}
        except (KeyError, TypeError, ValueError, OverflowError, OSError) as exc:
            raise Refused(f"a perp in exchangeInfo lacks a field ({type(exc).__name__}: {exc})"[:160]) from None
    trading = {s for s, row in out.items() if row["status"] == "TRADING"}
    if len(trading) < MIN_TRADING:
        raise Refused(f"exchangeInfo lists {len(trading)} trading USDT perps, {MIN_TRADING} needed: a short answer")
    for must in ("BTCUSDT", "ETHUSDT"):
        if must not in trading:
            raise Refused(f"exchangeInfo does not list {must} as trading: not a normal answer")
    return out


def fetch_listing(getter, now):
    """The exchange's USDT perps. A failed call is a Refused run, not an empty listing."""
    try:
        body = getter(URL, timeout=60)
    except Exception as exc:  # noqa: BLE001 - whatever failed, there is no listing to act on
        raise Refused(f"exchangeInfo failed ({type(exc).__name__}: {exc})"[:160]) from None
    return parse_listing(body, now)


# ---------------------------------------------------------------- what the panel saw
def panel_facts(path, listed=""):
    """{last_row, last_trade, flat, before} from one panel file: flat is the dates after last_trade with a zero-volume row.

    before is there when the file has trades from before the day `listed`, which no contract listed on that day made:
    {last: the latest of them, flat: how many zero-volume rows lie between it and `listed`, next: the first trade from
    `listed` on or "", days: traded days from then on, jump: how many times apart the closes of last and next are}. None
    when there is no file, no date or volume column, or it cannot be parsed. A row with no volume at all (an old
    funding-only row) is neither a trade nor proof of none.
    """
    try:
        frame = pd.read_csv(path, usecols=lambda c: c in ("date", "close", "volume_usd", "volume_base"))
    except (OSError, ValueError):
        return None
    if "date" not in frame.columns or not len(frame):
        return None
    vol = frame["volume_usd"] if "volume_usd" in frame.columns else pd.Series(float("nan"), index=frame.index)
    if "volume_base" in frame.columns:
        vol = vol.fillna(frame["volume_base"])
    if not vol.notna().any():
        return None
    days = frame["date"].astype(str).str.slice(0, 10)
    traded = days[vol > 0]
    last = traded.max() if len(traded) else ""
    out = {"last_row": days.max(), "last_trade": last, "flat": sorted(days[(vol == 0) & (days > last)]), "before": None}
    old, new = traded[traded < listed], traded[traded >= listed]
    if listed and len(old):
        jump = 1.0
        if len(new) and "close" in frame.columns:
            a, b = (float(frame["close"][days == day].iloc[-1]) for day in (old.max(), new.min()))
            jump = max(a / b, b / a) if a > 0 and b > 0 else 1.0
        out["before"] = {"last": old.max(), "flat": days[(vol == 0) & (days > old.max()) & (days < listed)].nunique(),
                         "next": new.min() if len(new) else "", "days": new.nunique(), "jump": jump}
    return out


def ask_klines(symbol, settled, yesterday, getter):
    """(confirmed, last day traded) from Binance's own daily bars from 3 days before the settlement day on.

    Confirmed only by bars: at least one came back and none after the settlement day has volume. No bars, or a call
    that failed, confirms nothing.
    """
    try:
        rows = ap.fetch_bars(symbol, _shift(settled, -3), yesterday, getter)
    except ap.BudgetStop:
        raise
    except Exception:  # noqa: BLE001 - an unconfirmed name is held, whatever the reason
        return False, None
    traded = [row["date"] for row in rows if row["volume_base"] > 0]
    if not rows or (traded and max(traded) > settled):
        return False, None
    return True, max(traded) if traded else settled


def broke_off(symbol, before, listed, yesterday, getter, out):
    """(the day the contract before the one listed on `listed` last traded, who says so), or (None, why it may be the same).

    before is panel_facts's. Days the file has no row for are asked of Binance: the symbol's bars next to the listing day,
    with no trade on a day before it, show the break. A symbol with a new contract answers with that one's bars only.
    """
    if before["jump"] >= PRICE_BREAK or before["flat"] >= FLAT_ROWS:
        return before["last"], "panel"
    if _shift(before["last"], 1) >= listed:
        return None, ("it traded through that day: the same contract as far as the panel shows" if before["next"] else
                      "its panel file has no day of it yet")
    if out["calls"] >= MAX_CALLS or out["stopped"]:
        return None, "its panel file lacks days before that: asked on a later run"
    out["calls"] += 1
    first = max(before["last"], _shift(listed, -10))
    try:
        bars = ap.fetch_bars(symbol, first, min(yesterday, _shift(listed, 3)), getter)
    except ap.BudgetStop as exc:
        out["stopped"], bars = str(exc)[:120], []
    except Exception:  # noqa: BLE001 - nothing is sure then, and a later run asks again
        bars = []
    if not bars:
        return None, "its panel file lacks days before that, and the klines do not say whether it traded on them"
    traded, day, quiet = {row["date"] for row in bars if row["volume_base"] > 0}, _shift(first, 1), False
    while day < listed:
        quiet, day = quiet or day not in traded, _shift(day, 1)
    if not quiet:
        return None, "it traded through that day per the klines: the same contract"
    return max([before["last"], *(d for d in traded if d < listed)]), "klines"


def relisted_notice(seen, old_end, days_in_file):
    """What the owner has to decide about a symbol with a new contract, or None: see the module text."""
    coin = seen["contract_type"] == "PERPETUAL" and seen["underlying_type"] in ("", "COIN")
    if not coin and not days_in_file:
        return None
    return {"since": seen["onboard_date"],
            "why": f"{_new(seen)}, the old one ended {old_end}"
                   + (f"; {days_in_file} days of the new one are in its file" if days_in_file else "")
                   + ("; not live until the owner decides" if coin else "")}


def decide(rows, listing, yesterday, getter, facts_of=None):
    """What the listing and the panel say about every Binance row. Nothing is written here.

    rows are the universe's Binance rows, one per symbol. Returns ended {symbol: how}, added, revived, held
    {symbol: why}, flat (trading, but no volume for FLAT_ROWS days), owner (the relisted names that need a decision),
    waiting and the rest the summary names.
    """
    facts_of = facts_of or (lambda symbol, listed: panel_facts(ap.path_for(symbol), listed))
    out = {"ended": {}, "added": {}, "revived": {}, "held": {}, "relisted": {}, "flat": {}, "settling": {},
           "waiting": {}, "not_coin": [], "pending": [], "ends_soon": {}, "absent_trading": [], "calls": 0,
           "stopped": None, "owner": {}}

    def relisted(symbol, seen, said, old_end, days_in_file):
        out["relisted"][symbol] = (f"{_new(seen)} listed {seen['onboard_date']}, the old one {said} {old_end}"
                                   + (f"; {days_in_file} days of the new one are in its file" if days_in_file else ""))
        notice = relisted_notice(seen, old_end, days_in_file)
        if notice and seen["status"] == "TRADING" and (symbol, seen["onboard_date"]) not in DECIDED:
            out["owner"][symbol] = notice

    since = _shift(yesterday, -RELIST_DAYS)
    listed = {s: seen["onboard_date"] for s, seen in listing.items() if seen["onboard_date"] > since}
    known = {symbol: facts_of(symbol, listed.get(symbol, "")) for symbol, row in rows.items() if row["delisted"] != "1"}
    # the day most live files end on: yesterday, or earlier while panel_append is behind
    ends = [facts["last_row"] for facts in known.values() if facts]
    out["panel_to"] = front = min(yesterday, statistics.median_low(ends)) if ends else yesterday
    recent = _shift(front, -2)
    for symbol, row in rows.items():
        seen = listing.get(symbol)
        if row["delisted"] == "1":
            if seen and seen["status"] == "TRADING":
                gone = row.get("delisting_date") or row["last_bar"]
                if seen["onboard_date"] > gone:
                    inside = (facts_of(symbol, seen["onboard_date"]) or {}).get("before")
                    relisted(symbol, seen, "ended", gone, inside["days"] if inside else 0)
                else:
                    out["revived"][symbol] = f"trading since {seen['onboard_date']}, was marked delisted {gone}"
            continue
        facts = known[symbol]
        before = facts and facts["before"]
        if before:
            last, how = broke_off(symbol, before, seen["onboard_date"], yesterday, getter, out)
            if last:
                out["ended"][symbol] = {"last": last, "settled": None, "by": how, "basis": "relisted",
                                        "flat_rows": before["flat"]}
                relisted(symbol, seen, "last traded", last, before["days"])
                continue
            if seen["status"] == "TRADING":
                out["held"][symbol] = f"the exchange now lists it since {seen['onboard_date']}, but {how}"
                continue
        if seen and seen["status"] == "TRADING":
            if seen["settle_date"]:
                out["ends_soon"][symbol] = seen["settle_date"]
            if facts and len(facts["flat"]) >= FLAT_ROWS:
                out["flat"][symbol] = f"trading per the exchange, no volume since {facts['last_trade'] or 'the first row'}"
            continue
        if seen is None:
            if facts is None:
                out["held"][symbol] = "not in the listing, and no panel file to confirm it ended"
            elif facts["last_trade"] >= recent:
                out["absent_trading"].append(symbol)
            elif len(facts["flat"]) >= FLAT_ROWS and facts["last_trade"]:
                out["ended"][symbol] = {"last": facts["last_trade"], "settled": None, "by": "panel",
                                        "basis": "not_listed", "flat_rows": len(facts["flat"])}
            else:
                out["held"][symbol] = (f"not in the listing; the panel has {len(facts['flat'])} zero-volume days after "
                                       f"{facts['last_trade'] or 'nothing'}, {FLAT_ROWS} needed")
            continue
        settled = seen["settle_date"]
        if seen["status"] not in ENDED:
            out["held"][symbol] = f"status {seen['status']}: neither trading nor settled"
        elif not settled:
            out["held"][symbol] = f"status {seen['status']} without a settlement date"
        elif settled >= yesterday:
            out["settling"][symbol] = settled  # the day after it has not closed, so there is no bar to confirm with
        elif facts and facts["last_trade"] > settled:
            out["held"][symbol] = f"settled {settled} per the exchange, but the panel has volume on {facts['last_trade']}"
        elif facts and any(day > settled for day in facts["flat"]):
            out["ended"][symbol] = {"last": facts["last_trade"] or settled, "settled": settled, "by": "panel",
                                    "basis": "exchange_settled", "flat_rows": len(facts["flat"])}
        elif out["calls"] >= MAX_CALLS or out["stopped"]:
            out["held"][symbol] = f"settled {settled}; the panel file stops before it, asked on a later run"
        else:
            out["calls"] += 1
            try:
                sure, last = ask_klines(symbol, settled, yesterday, getter)
            except ap.BudgetStop as exc:
                out["stopped"] = str(exc)[:120]
                sure, last = False, None
            if sure:
                out["ended"][symbol] = {"last": last, "settled": settled, "by": "klines",
                                        "basis": "exchange_settled", "flat_rows": 0}
            else:
                out["held"][symbol] = f"settled {settled} per the exchange, not confirmed by the panel or the klines"
    for symbol, seen in listing.items():
        if symbol in rows:
            continue
        if seen["contract_type"] != "PERPETUAL" or seen["underlying_type"] != "COIN":
            out["not_coin"].append(symbol)
        elif seen["status"] == "TRADING":
            if _shift(seen["onboard_date"], WAIT_DAYS) > yesterday:
                out["waiting"][symbol] = seen["onboard_date"]
            else:
                out["added"][symbol] = seen["onboard_date"]
        elif seen["status"] not in ENDED:
            out["pending"].append(symbol)
    return out


def guard(found, yesterday, allow_retire=None):
    """Refused when the answer looks short or a run would change more names than one day can explain."""
    absent = found["absent_trading"]
    if len(absent) > MAX_ABSENT:
        raise Refused(f"the listing lacks {len(absent)} live names that traded in the last 3 days the panel has, to "
                      f"{found['panel_to']} ({' '.join(sorted(absent)[:5])}...), {MAX_ABSENT} allowed: a short answer")
    for symbol in absent:
        found["held"][symbol] = f"not in the listing, but it traded in the last 3 days the panel has, to {found['panel_to']}"
    fresh = fresh_names(found, yesterday)
    if len(fresh) > MAX_FRESH and allow_retire != len(fresh):
        raise Refused(f"{len(fresh)} names would be retired that stopped in the last {FRESH_DAYS} days or were listed anew "
                      f"({' '.join(fresh[:5])}...), {MAX_FRESH} allowed; after checking them, --allow-retire {len(fresh)}")
    if len(found["added"]) > MAX_ADD:
        raise Refused(f"{len(found['added'])} names would be added, {MAX_ADD} allowed")


def fresh_names(found, yesterday):
    """The names that ended lately, and the ones whose symbol has a new contract: each day they stay joins a day of it."""
    cut = _shift(yesterday, -FRESH_DAYS)
    return sorted((s for s, how in found["ended"].items() if how["last"] > cut or how["basis"] == "relisted"),
                  key=lambda s: found["ended"][s]["last"])


def batch(found, yesterday, size=BATCH):
    """The names that leave in this run: the fresh ones first, then the backlog, oldest settlement first."""
    fresh = fresh_names(found, yesterday)
    rest = sorted((s for s in found["ended"] if s not in fresh), key=lambda s: (found["ended"][s]["last"], s))
    return (fresh + rest)[:max(size, len(fresh))]


# ---------------------------------------------------------------- the files
def read_rows(path):
    with open(path, newline="", encoding="utf-8") as handle:
        reader = csv.DictReader(handle)
        return list(reader.fieldnames or []), list(reader)


def write_rows(path, fields, rows):
    def write(handle):
        writer = csv.DictWriter(handle, fieldnames=fields, lineterminator="\n", extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    data_guard.write_atomic(path, write)


def binance_rows(table):
    """{symbol: row} for the Binance rows. A symbol listed twice becomes one row: the widest dates, live if either is."""
    out = {}
    for row in table:
        if row["exchange"] != "binance":
            continue
        row = {**row, "delisted": "1" if str(row["delisted"]).strip() in ("1", "1.0", "True") else "0"}
        had = out.get(row["symbol"])
        if had is None:
            out[row["symbol"]] = row
            continue
        keep = min((had, row), key=lambda r: r["delisted"])
        out[row["symbol"]] = {**keep, "first_bar": min(had["first_bar"], row["first_bar"]),
                              "last_bar": max(had["last_bar"], row["last_bar"])}
    return out


def new_universe(table, rows, found, leaving, yesterday):
    """The whole table after this run: other venues as read, every Binance name that was there still there."""
    after = {}
    for symbol, row in rows.items():
        row = dict(row)
        if symbol in leaving:
            how = found["ended"][symbol]
            row.update(last_bar=how["last"], delisted="1", delisting_date=how["last"], delisted_basis=how["basis"])
        elif symbol in found["revived"]:
            row.update(last_bar=yesterday, delisted="0", delisting_date="", delisted_basis="")
        elif row["delisted"] == "0":
            row["last_bar"] = max(row["last_bar"], yesterday)
        after[symbol] = row
    for symbol, listed in found["added"].items():
        after[symbol] = {"exchange": "binance", "symbol": symbol, "first_bar": listed, "last_bar": yesterday,
                         "delisted": "0", "delisting_date": "", "delisted_basis": ""}
    others = [row for row in table if row["exchange"] != "binance"]
    out = sorted(others + list(after.values()), key=lambda r: (r["exchange"], r["symbol"]))
    before = {(r["exchange"], r["symbol"]) for r in table}
    lost = before - {(r["exchange"], r["symbol"]) for r in out}
    if lost:  # cannot happen by construction; a name must never leave the file
        raise Refused(f"the new table would lose {len(lost)} names ({sorted(lost)[:3]})")
    return out, after


def new_span(span_rows, after, yesterday):
    """binance_span.csv with the same ends as the universe. Every live name ends on the same day, yesterday.

    delisted_pull and pit.span_rows call a name dead when it ends before the file's newest date, so the live names
    must all move together.
    """
    out, seen = [], set()
    for row in span_rows:
        symbol = row["symbol"]
        if symbol in seen:
            continue
        seen.add(symbol)
        row = dict(row)
        now = after.get(symbol)
        if now is not None and now["last_bar"] != row["last"]:
            moved = (date.fromisoformat(now["last_bar"]) - date.fromisoformat(row["last"][:10])).days
            if str(row.get("days", "")).isdigit():
                row["days"] = max(1, int(row["days"]) + moved)
            row["last"] = now["last_bar"]
        out.append(row)
    for symbol, now in after.items():
        if symbol not in seen:
            days = (date.fromisoformat(now["last_bar"]) - date.fromisoformat(now["first_bar"][:10])).days + 1
            out.append({"symbol": symbol, "first": now["first_bar"], "last": now["last_bar"], "days": max(1, days)})
    return sorted(out, key=lambda r: r["symbol"])


def merge_listings(old_rows, listing, today):
    """Every perp seen so far: the ones listed now as they are now, the ones gone with status 'not_listed'."""
    out = {row["symbol"]: dict(row) for row in old_rows}
    for row in out.values():
        if row["symbol"] not in listing:
            row["status"] = "not_listed"
    for symbol, seen in listing.items():
        had = out.get(symbol, {})
        out[symbol] = {"symbol": symbol, **seen, "first_seen": had.get("first_seen") or today, "last_seen": today}
    return [out[symbol] for symbol in sorted(out)]


def run(getter=None, now=None, dry_run=False, allow_retire=None):
    """One refresh. Raises Refused, with nothing written, when a guard fails. Returns the run's summary."""
    getter = getter or (lambda url, timeout=30: rate_budget.get(url, timeout=timeout))
    now = now or datetime.now(timezone.utc)
    today = now.strftime("%Y-%m-%d")
    yesterday = _shift(today, -1)
    try:
        fields, table = read_rows(ap.UNIVERSE)
    except OSError as exc:
        raise Refused(f"data/universe.csv cannot be read ({type(exc).__name__})") from None
    if not set(UNIVERSE_FIELDS) <= set(fields):
        raise Refused(f"data/universe.csv lacks columns {sorted(set(UNIVERSE_FIELDS) - set(fields))}")
    rows = binance_rows(table)
    if "BTCUSDT" not in rows:
        raise Refused("data/universe.csv has no binance BTCUSDT row: not the table this script keeps")
    repeated = sum(1 for row in table if row["exchange"] == "binance") - len(rows)
    listing = fetch_listing(getter, now)
    found = decide(rows, listing, yesterday, getter)
    out = {"date": today, "yesterday": yesterday, "live_before": sum(r["delisted"] == "0" for r in rows.values()),
           "listed_perps": len(listing), "repeated_rows_joined": repeated, "found": found, "dry_run": dry_run}
    try:
        guard(found, yesterday, allow_retire)
    except Refused as exc:
        exc.summary = out  # the names behind the number, for the record
        raise
    leaving = batch(found, yesterday)
    table_after, after = new_universe(table, rows, found, set(leaving), yesterday)
    out.update(retired={s: found["ended"][s] for s in leaving}, left=len(found["ended"]) - len(leaving),
               live_after=sum(r["delisted"] == "0" for r in after.values()), span_written=False)
    if dry_run:
        return out
    has_span = os.path.exists(SPAN)
    if has_span:
        span_fields, span = read_rows(SPAN)
        has_span = {"symbol", "first", "last"} <= set(span_fields)
    if leaving or found["added"] or found["revived"]:
        keep_copies(today)
    if has_span:
        write_rows(SPAN, span_fields, new_span(span, after, yesterday))
        out["span_written"] = True
    write_rows(ap.UNIVERSE, fields, table_after)
    old = read_rows(LISTINGS)[1] if os.path.exists(LISTINGS) else []
    write_rows(LISTINGS, LISTING_FIELDS, merge_listings(old, listing, today))
    os.makedirs(os.path.dirname(RELISTED_STATE), exist_ok=True)
    data_guard.write_atomic(RELISTED_STATE, lambda handle: json.dump(found["owner"], handle, indent=1, sort_keys=True))
    return out


def keep_copies(today):
    """The two files as they were before the first change of the day."""
    os.makedirs(HISTORY, exist_ok=True)
    for path in (ap.UNIVERSE, SPAN):
        copy = os.path.join(HISTORY, f"{today}_{os.path.basename(path)}")
        if os.path.exists(path) and not os.path.exists(copy):
            with open(path, "rb") as source:
                body = source.read()
            data_guard.write_atomic(copy, lambda handle: handle.write(body), mode="wb")


# ---------------------------------------------------------------- what the run says
def _names(names):
    names = list(names)
    return " ".join(names[:SHOW]) + (f" and {len(names) - SHOW} more" if len(names) > SHOW else "")


def lines(out):
    """One line per kind of name that needs a look, then the SUMMARY, last and under 300 characters."""
    found, text = out["found"], []
    if out["retired"]:
        text.append("RETIRED universe_refresh: " + _names(f"{s} (last traded {h['last']})" for s, h in out["retired"].items()))
    if found["added"]:
        text.append("ADDED universe_refresh: " + _names(f"{s} (listed {d})" for s, d in found["added"].items()))
    for key, label in (("revived", "REVIVED"), ("relisted", "RELISTED"), ("held", "HELD"), ("flat", "FLAT")):
        if found[key]:
            text.append(f"{label} universe_refresh: " + "; ".join(
                f"{s}: {why}" for s, why in list(found[key].items())[:SHOW])
                + (f"; and {len(found[key]) - SHOW} more" if len(found[key]) > SHOW else ""))
    if found["ends_soon"]:
        text.append("ENDS-SOON universe_refresh: " + _names(f"{s} {d}" for s, d in sorted(
            found["ends_soon"].items(), key=lambda kv: kv[1])))
    text.append(f"SUMMARY universe_refresh {out['date']}{' dry run' if out['dry_run'] else ''}: live {out['live_before']} -> "
                f"{out['live_after']}; {len(out['retired'])} retired, {out['left']} settled left for the next runs, "
                f"{len(found['settling'])} settling, {len(found['added'])} added, {len(found['waiting'])} listed under "
                f"{WAIT_DAYS} days, {len(found['held'])} held, {len(found['relisted'])} relisted, "
                f"{len(found['not_coin'])} not coins")
    return text


def record(payload, writer=None):
    if writer is None:
        from regime_tester.results_io import write_result as writer
    return writer("binance_listing", payload, inputs=["data/universe.csv"])


def main(argv=None, getter=None, now=None, writer=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--dry-run", action="store_true", help="say what would change; writes nothing")
    parser.add_argument("--allow-retire", type=int, help="let one run retire exactly this many fresh names")
    args = parser.parse_args(argv)
    code, refused = 0, None
    try:
        out = run(getter=getter, now=now, dry_run=args.dry_run, allow_retire=args.allow_retire)
        text = lines(out)
    except Refused as exc:
        refused, code = str(exc), 3
        out = getattr(exc, "summary", None) or {"date": (now or datetime.now(timezone.utc)).strftime("%Y-%m-%d")}
        text = [f"REFUSED universe_refresh {out['date']}: {refused}; nothing written"]
    if not args.dry_run:
        try:
            record({**out, "refused": refused}, writer)
        except Exception as exc:  # noqa: BLE001 - the files are written either way; only the record is missing
            print(f"UNSTAMPED universe_refresh: {type(exc).__name__}: {exc}"[:200])
            code = code or 1
    for line in text:
        print(line)
    return code


if __name__ == "__main__":
    sys.exit(main())
