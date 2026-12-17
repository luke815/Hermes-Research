"""Daily history for the listed names, resumable, through the shared bucket.

One file per name in data/panel_xs/, written as soon as that name is fetched, so
a killed run resumes from the names already saved. Binance serves 1,500 daily
bars in one call, which covers the history the panel needs, so each name is one
call for price and volume and one for funding. Open interest history is capped
by the vendor at about a month, so it is pulled once per name and recorded as
short rather than padded.

Bybit and OKX are the same shape, one call per name per series, and they run
after Binance because Binance is the largest and the one the book reads.

The fetched bars are merged into the name's existing file: rows and columns
the fetch does not carry (older history, high and low) are kept. Each batch
declares the files it wrote to data_guard. A name that fails or comes back
empty waits for the next UTC day, so it cannot hold the front of the queue,
and after FAIL_DAYS such days it is left alone and reported. BREAK_AFTER
errors in a row end the cycle, so a vendor outage costs a few requests per
cycle and a day's wait for a few names, not a permanent skip for every name
the cycle reached.

Usage: python3 scripts/pull_listed_history.py
"""

import json
import os
import sys
import time
from datetime import datetime, timezone

# procmgr restarts from a clean environment, which does not have the user
# site on its path. The libraries live there, so the script adds them itself.
_SITE = "/opt/data/.local/lib/python3.14/site-packages"
if _SITE not in sys.path:
    sys.path.insert(0, _SITE)

import pandas as pd

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import data_guard
import rate_budget
from rate_budget import BudgetStop

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PANEL = os.path.join(ROOT, "data", "panel_xs")
PROGRESS = os.path.join(ROOT, "ops", "listed_pull.json")
FAIL_DAYS = 3  # UTC days a name may fail or come back empty before it is left alone
BREAK_AFTER = 3  # errors in a row that end the cycle: the vendor is refusing, not one name


def _progress():
    """{"done": names tried, "failed": {name: UTC days it failed or came back empty}}.

    A damaged file (the old writer did not sync it) reads as empty, so the daemon
    keeps working instead of failing every cycle; the next mark replaces it.
    """
    try:
        with open(PROGRESS) as handle:
            state = json.load(handle)
        return {"done": list(state.get("done", [])), "failed": dict(state.get("failed", {}))}
    except FileNotFoundError:
        return {"done": [], "failed": {}}
    except (ValueError, AttributeError, TypeError) as exc:
        print(f"{PROGRESS} unreadable ({type(exc).__name__}), read as empty", flush=True)
        return {"done": [], "failed": {}}


def _save_progress(state):
    os.makedirs(os.path.dirname(PROGRESS), exist_ok=True)
    data_guard.write_atomic(PROGRESS, lambda handle: json.dump(state, handle))


def mark(symbol, failed_on=None):
    """Record a name as tried. A name written forgets its failures; failed_on adds that day to them."""
    state = _progress()
    state["done"] = sorted(set(state["done"]) | {symbol})
    if failed_on is None:
        state["failed"].pop(symbol, None)
    else:
        state["failed"][symbol] = sorted(set(state["failed"].get(symbol, [])) | {failed_on})
    _save_progress(state)


def binance_klines(symbol):
    from urllib.parse import quote
    url = ("https://fapi.binance.com/fapi/v1/klines?symbol="
           + quote(symbol, safe="") + "&interval=1d&limit=1500")
    rows = json.loads(rate_budget.get(url, timeout=30))
    return [{"date": datetime.fromtimestamp(r[0] / 1000, timezone.utc).strftime("%Y-%m-%d"),
             "close": float(r[4]), "volume_base": float(r[5]), "volume_usd": float(r[7])}
            for r in rows]


def bybit_klines(symbol):
    from urllib.parse import quote
    url = ("https://api.bybit.com/v5/market/kline?category=linear&symbol="
           + quote(symbol, safe="") + "&interval=D&limit=1000")
    got = json.loads(rate_budget.get(url, timeout=30))
    return [{"date": datetime.fromtimestamp(int(r[0]) / 1000, timezone.utc).strftime("%Y-%m-%d"),
             "close": float(r[4]), "volume_base": float(r[5])}
            for r in got.get("result", {}).get("list", [])]


def bybit_funding(symbol):
    """Daily funding as the sum of the day's settlements, with the interval.

    The last print of the day is not the day's funding: an 8-hour venue
    settles three times and a 1-hour venue twenty-four. The interval is stored
    beside the sum so the two are not read as the same quantity.
    """
    from urllib.parse import quote
    from regime_tester.panel_integrity import sum_funding
    url = ("https://api.bybit.com/v5/market/funding/history?category=linear&symbol="
           + quote(symbol, safe="") + "&limit=200")
    got = json.loads(rate_budget.get(url, timeout=30))
    rows = got.get("result", {}).get("list", [])
    prints = [(int(row["fundingRateTimestamp"]), float(row["fundingRate"])) for row in rows]
    hours = _interval_hours(prints, default=8)
    return sum_funding(prints, hours)


def okx_klines(symbol):
    from urllib.parse import quote
    url = ("https://www.okx.com/api/v5/market/candles?instId="
           + quote(symbol, safe="") + "&bar=1D&limit=300")
    got = json.loads(rate_budget.get(url, timeout=30))
    return [{"date": datetime.fromtimestamp(int(r[0]) / 1000, timezone.utc).strftime("%Y-%m-%d"),
             "close": float(r[4]), "volume_base": float(r[5])}
            for r in got.get("data", [])]


def _interval_hours(prints, default):
    """Hours between consecutive settlements, from the prints themselves."""
    stamps = sorted({int(stamp) for stamp, _rate in prints})
    gaps = [b - a for a, b in zip(stamps, stamps[1:]) if b > a]
    if not gaps:
        return default
    hours = round(min(gaps) / 3_600_000)
    return hours if hours in (1, 4, 8) else default


def binance_funding(symbol):
    """Daily funding as the sum of the day's settlements, with the interval."""
    from urllib.parse import quote
    from regime_tester.panel_integrity import sum_funding
    url = ("https://fapi.binance.com/fapi/v1/fundingRate?symbol="
           + quote(symbol, safe="") + "&limit=1000")
    rows = json.loads(rate_budget.get(url, timeout=30))
    prints = [(int(r["fundingTime"]), float(r["fundingRate"])) for r in rows]
    return sum_funding(prints, _interval_hours(prints, default=8))


def _attach_funding(frame, funding):
    """Map a daily sum onto the price rows and keep the interval beside it."""
    if funding and isinstance(next(iter(funding.values())), dict):
        frame["funding_rate"] = frame["date"].map(
            lambda day: funding.get(day, {}).get("funding_rate"))
        frame["funding_interval_hours"] = frame["date"].map(
            lambda day: funding.get(day, {}).get("funding_interval_hours"))
    else:
        frame["funding_rate"] = frame["date"].map(funding)
    return frame


def merge_bars(old, new):
    """The stored rows with the fetched ones merged in, column order kept.

    The fetch covers the latest 1,500 days (Bybit 1,000, OKX 300) of close and
    volume. Replacing the file with it dropped high, low and every older row,
    which the health check read as a shrink. Here a date or a column the fetch
    does not carry keeps what the file had; on a date both have, a fetched value
    replaces the stored one, and a blank in the fetch never blanks a stored value.
    Stored rows with no date column cannot be merged: that raises, and the caller
    leaves the file as it is rather than replace it with the fetch.
    """
    if old is None or old.empty:
        return new
    if "date" not in old.columns:
        raise ValueError(f"stored file has {len(old)} rows and no date column; not replaced")
    old = old.assign(date=old["date"].astype(str).str.slice(0, 10)).drop_duplicates("date", keep="first")
    new = new.assign(date=new["date"].astype(str).str.slice(0, 10)).drop_duplicates("date", keep="last")
    merged = new.set_index("date").combine_first(old.set_index("date")).reset_index()
    columns = list(old.columns) + [c for c in new.columns if c not in old.columns]
    return merged[columns]


def write_bars(path, bars, funding=None):
    """Merge one name's fetched bars into its file, sorted, with future bars and duplicate dates removed.

    Returns False and leaves the file alone when the fetch came back empty.
    """
    from regime_tester.panel_integrity import clean_frame
    if not bars:
        return False
    frame = pd.DataFrame(bars)
    if funding is not None:
        frame = _attach_funding(frame, funding)
    # An unreadable file raises here and is skipped by the caller, never overwritten.
    old = None
    if os.path.exists(path) and os.path.getsize(path) > 0:
        old = pd.read_csv(path, float_precision="round_trip")
    frame = clean_frame(merge_bars(old, frame))
    data_guard.write_atomic(path, lambda handle: frame.to_csv(handle, index=False))
    return True


def write_name(symbol, price, funding):
    return write_bars(os.path.join(PANEL, f"binance_{symbol}.csv"), price, funding)


def needs_pull(exchange, symbol):
    """True when the name's file is missing or, on Binance and Bybit, has no funding column.

    The OKX pull carries no funding, so an OKX file is complete once it exists.
    Only the header line is read: this runs for every listed name every cycle.
    """
    path = os.path.join(PANEL, f"{exchange}_{symbol}.csv")
    if not os.path.exists(path):
        return True
    if exchange == "okx":
        return False
    with open(path) as handle:
        return "funding_rate" not in handle.readline().strip().split(",")


def cycle(ctx, today=None):
    """One chunk of listed names, then return. Binance first, then Bybit, then OKX.

    A name that failed or came back empty today waits for tomorrow. Before, a name
    that kept failing stayed at the front of the queue and was fetched every cycle,
    and the cycle never got past it to the next venue. A name that failed on
    FAIL_DAYS days is reported per venue as not_retried; delete its entry under
    "failed" in ops/listed_pull.json to try it again. A name written once and
    still needing a pull (its funding column gone since) is pulled again, as before.
    """
    today = today or datetime.now(timezone.utc).strftime("%Y-%m-%d")
    universe = pd.read_csv(os.path.join(ROOT, "data", "universe.csv"))
    failed = _progress()["failed"]
    queues, not_retried, waiting = {}, {}, {}
    for exchange in ("binance", "bybit", "okx"):
        listed = universe[(universe.exchange == exchange) & (universe.delisted == 0)]
        needed = [s for s in dict.fromkeys(listed.symbol) if needs_pull(exchange, s)]  # a name listed twice is one name
        days = {s: failed.get(f"{exchange}_{s}", []) for s in needed}
        queues[exchange] = [s for s in needed if len(days[s]) < FAIL_DAYS and today not in days[s]]
        not_retried[exchange] = sum(1 for s in needed if len(days[s]) >= FAIL_DAYS)
        waiting[exchange] = len(needed) - len(queues[exchange]) - not_retried[exchange]
    for exchange, todo in queues.items():
        if not todo:
            continue
        saved, skipped, written, in_row, stopped = 0, 0, [], 0, None
        try:
            for symbol in todo[:25]:
                path = os.path.join(PANEL, f"{exchange}_{symbol}.csv")
                try:
                    if exchange == "binance":
                        wrote = write_name(symbol, binance_klines(symbol), binance_funding(symbol))
                    elif exchange == "bybit":
                        bars = bybit_klines(symbol)
                        wrote = bool(bars) and write_bars(path, bars, bybit_funding(symbol))
                    else:
                        wrote = write_bars(path, okx_klines(symbol))
                except BudgetStop as exc:
                    stopped = str(exc)[:120]
                    break
                except Exception as exc:  # noqa: BLE001
                    mark(f"{exchange}_{symbol}", failed_on=today)
                    skipped += 1
                    in_row += 1
                    print(f"skip {exchange} {symbol}: {exc}", flush=True)
                    if in_row >= BREAK_AFTER:
                        # A timeout, a 5xx or an IP ban fails every name alike: stop
                        # here rather than mark the rest of the chunk as failed today.
                        stopped = f"{in_row} errors in a row, last: {exc}"[:120]
                        break
                    continue
                in_row = 0
                if wrote:
                    written.append(os.path.basename(path))
                    mark(f"{exchange}_{symbol}")
                else:
                    # The vendor answered with no bars: nothing written, ask again tomorrow.
                    mark(f"{exchange}_{symbol}", failed_on=today)
                saved += 1
        finally:
            # only the files this batch wrote, so a change nobody declared still shows in the check
            if written:
                data_guard.declare("data/panel_xs", written, f"listed_pull: {len(written)} {exchange} names merged")
        out = {"exchange": exchange, "saved": saved, "skipped": skipped, "written": len(written),
               "remaining": max(0, len(todo) - saved - skipped), "not_retried": not_retried, "waiting": waiting}
        if stopped:
            out["stopped"] = stopped
        out["status_line"] = _status_line(out)
        return out
    out = {"remaining": 0, "not_retried": not_retried, "waiting": waiting}
    out["status_line"] = _status_line(out)
    return out


def _status_line(out):
    """The cycle's counts on one line.

    run_loop refreshes status_line in the heartbeat every cycle; every other key
    keeps the first cycle's value there, so not_retried read from the heartbeat
    would be stale.
    """
    head = (f"{out['exchange']}: {out['written']} written, {out['skipped']} failed, {out['remaining']} left"
            if "exchange" in out else "nothing left to pull")
    given_up = ", ".join(f"{venue} {n}" for venue, n in out["not_retried"].items() if n)
    waiting = ", ".join(f"{venue} {n}" for venue, n in out["waiting"].items() if n)
    return (head + (f"; given up after {FAIL_DAYS} days: {given_up}" if given_up else "")
            + (f"; waiting for tomorrow: {waiting}" if waiting else "")
            + (f"; stopped: {out['stopped'][:60]}" if out.get("stopped") else ""))


if __name__ == "__main__":
    from daemon_base import run_loop
    run_loop("listed_pull", interval_sec=150, cycle=cycle, align=False, max_cycle_sec=150)
