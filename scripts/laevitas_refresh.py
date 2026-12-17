"""Refill the last 14 days of the market-level Laevitas series.

The scheduler runs this. A day already saved is left alone, and a day that
is missing, including one deleted after the last run, is requested again and
written back. No model action is involved.

The routes are the v1 history endpoints from data/laevitas/INVENTORY.md.
The result goes through write_result under a name the scheduler does not use,
because the scheduler writes its own record at results/<date>_laevitas_refresh.json
and that write used to erase the one this script had just made.

It also extends six daily series that only the retired MCP job used to write
(backlog N10): basis, OI-weighted funding and realized vol for BTC and ETH,
each into its own data/raw/<stem>_v.json, never into the older files. The
route is the v2 funding-history one scripts/fetch_window.py built the basis
history from. Each series is guarded on its own; a page that fails the guard
writes nothing, prints one line naming the series and the reason, and the run
exits 3, which recover records as a FAIL and does not retry.
"""

import json
import math
import os
import re
import sys
import urllib.parse
from datetime import datetime, timedelta, timezone

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import rate_budget  # noqa: E402
from regime_tester.results_io import write_result  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
STORE = os.path.join(ROOT, "data", "raw")
BASE = "https://api.laevitas.ch"
WINDOW = 14

# stem, route. The stem is what regime_tester.derivatives globs on.
SERIES = (
    ("rr_btc", "/historical/options/type/risk_reversal/deribit/BTC/25d"),
    ("rr_eth", "/historical/options/type/risk_reversal/deribit/ETH/25d"),
    ("skew_btc", "/historical/options/type/skew/deribit/BTC/25d"),
    ("skew_eth", "/historical/options/type/skew/deribit/ETH/25d"),
    ("atm_iv_btc", "/historical/options/atm_iv/deribit/BTC"),
    ("atm_iv_eth", "/historical/options/atm_iv/deribit/ETH"),
    ("dvol_btc", "/historical/options/dvol/deribit/BTC"),
    ("dvol_eth", "/historical/options/dvol/deribit/ETH"),
    ("iv_rv_btc", "/historical/options/iv_rv/deribit/BTC"),
    ("iv_rv_eth", "/historical/options/iv_rv/deribit/ETH"),
)


def key():
    for line in open("/opt/data/.env"):
        if line.startswith("LAEVITAS_API_KEY="):
            return line.split("=", 1)[1].strip().strip('"').strip("'")
    raise SystemExit("LAEVITAS_API_KEY missing")


def days(today, window=WINDOW):
    """The last `window` closed days. Today has no daily bar yet."""
    end = datetime.strptime(today, "%Y-%m-%d").date() - timedelta(days=1)
    return [(end - timedelta(days=offset)).isoformat() for offset in range(window - 1, -1, -1)]


def _day(stamp):
    stamp = int(stamp)
    if stamp > 10_000_000_000:
        stamp //= 1000
    return datetime.fromtimestamp(stamp, timezone.utc).date().isoformat()


def saved_days(stem):
    """Dates already on disk for one series, across every daily file."""
    found = set()
    if not os.path.isdir(STORE):
        return found
    for filename in os.listdir(STORE):
        if not filename.startswith(stem + "_") or not filename.endswith(".json"):
            continue
        try:
            payload = json.load(open(os.path.join(STORE, filename)))
        except (OSError, json.JSONDecodeError):
            continue
        rows = payload if isinstance(payload, list) else payload.get("items", [])
        found.update(_day(row["date"]) for row in rows if isinstance(row, dict) and row.get("date"))
    return found


def missing(stem, today, window=WINDOW):
    return [day for day in days(today, window) if day not in saved_days(stem)]


def fetch(route, start, end, getter=None):
    url = f"{BASE}{route}?start={start}&end={end}&granularity=1d&page=1&limit=100"
    getter = getter or rate_budget.get_json
    body = getter(url, {"apikey": key(), "User-Agent": "Mozilla/5.0"}, timeout=60, allowance="laevitas")
    data = body.get("data", body) if isinstance(body, dict) else {}
    return data.get("items", [])


def refill(today, getter=None):
    """Write back every missing day in the window. Returns what was filled."""
    os.makedirs(STORE, exist_ok=True)
    filled = {}
    for stem, route in SERIES:
        gaps = missing(stem, today)
        if not gaps:
            filled[stem] = []
            continue
        rows = fetch(route, gaps[0], gaps[-1], getter)
        wanted = set(gaps)
        got = [row for row in rows if _day(row.get("date", 0)) in wanted]
        if got:
            path = os.path.join(STORE, f"{stem}_gap.json")
            have = []
            if os.path.exists(path):
                try:
                    have = json.load(open(path))
                except json.JSONDecodeError:
                    have = []
            seen = {row.get("date") for row in have}
            have.extend(row for row in got if row.get("date") not in seen)
            tmp = path + ".tmp"
            json.dump(have, open(tmp, "w"))
            os.replace(tmp, path)
        filled[stem] = sorted({_day(row["date"]) for row in got})
    return filled


# ---------------------------------------------------------------- the six daily series of backlog N10
# The retired MCP job was their only writer; it last wrote 2026-11-28. The route and query are the ones
# scripts/fetch_window.py built the basis history from, with the key and getter the option series above use.
V2 = "https://apiv2.laevitas.ch/api/v1/derivatives/funding-history"
OVERLAP = 14  # days before the last saved day that are asked for again and must agree with what is saved
SPAN = 60  # days asked for in one run at most, the overlap included: a longer gap closes over a few runs
MIN_OVERLAP = 5  # overlap days the guard needs before it trusts a page
AGREE = 0.8  # share of the overlap days that must agree
ABS_TOL, REL_TOL = 1e-4, 1e-3  # the vendor may revise a stored value
LIMIT = 200  # rows per page, as fetch_window.py asks: SPAN days fit in one page
MAX_PAGES = 5
GUARD_EXIT = 3
DAY_MS = 86_400_000
FUNDING_KEYS = ("funding", "funding_c", "funding_u")  # what regime_tester/derivatives.py reads

# stem, v2 series, currency, extra parameters, row kind. The rows go to data/raw/<stem>_v.json.
#   venue: futures_annualized_basis at the 90-day tenor, one value per exchange (BINANCE, OKX, ...); the panel's
#          basis is their mean. The OI-weighted tenor curve the old job saved under the same stem from 2026-11-05
#          is a different quantity and is never continued.
#   funding: oi_weighted_funding, all, coin- and USD-margined.
#   lookback: realized_volatility, one value per lookback in days (3 .. 365).
# Every request says resolution=1d: realized_volatility defaults to 1h, and the saved rows are 00:00 UTC samples.
DAILY = (
    ("basis_btc", "futures_annualized_basis", "BTC", {"days": 90}, "venue"),
    ("basis_eth", "futures_annualized_basis", "ETH", {"days": 90}, "venue"),
    ("oiw_funding_btc", "oi_weighted_funding", "BTC", {}, "funding"),
    ("oiw_funding_eth", "oi_weighted_funding", "ETH", {}, "funding"),
    ("rv_btc", "realized_volatility", "BTC", {}, "lookback"),
    ("rv_eth", "realized_volatility", "ETH", {}, "lookback"),
)


class Refused(Exception):
    """The vendor's page failed the guard, so nothing is written for that series."""


def _number(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def _numeric_keys(row):
    return [k for k, v in row.items() if k != "date" and _number(v)]


def same_quantity(kind, row):
    """Whether a saved row is the quantity this series continues.

    A basis row counts only when every numeric key is a venue name, as regime_tester.panel.venue_mean reads it:
    the rows keyed '7' .. '365' in the same files are the tenor curve.
    """
    keys = _numeric_keys(row)
    if kind == "venue":
        return bool(keys) and all(str(k).isalpha() for k in keys)
    if kind == "lookback":
        return bool(keys) and all(str(k).isdigit() for k in keys)
    return _number(row.get("funding"))


def saved_daily(stem, kind):
    """Saved rows of the same quantity, one per UTC day, across every file of the stem.

    The _p<n> and _t<n> files are hourly windows and are left out, as the loaders leave them out. The producer's
    own <stem>_v.json is read last, so its row is the one kept for a day an older file also has.
    """
    found = {}
    if not os.path.isdir(STORE):
        return found
    names = sorted(n for n in os.listdir(STORE)
                   if n.startswith(stem) and n.endswith(".json") and not re.search(r"_[pt]\d+\.json$", n))
    names.sort(key=lambda n: n == f"{stem}_v.json")
    for name in names:
        try:
            with open(os.path.join(STORE, name)) as fh:
                payload = json.load(fh)
        except (OSError, json.JSONDecodeError):
            continue
        rows = payload.get("items") if isinstance(payload, dict) else payload
        for row in rows if isinstance(rows, list) else []:
            if isinstance(row, dict) and _number(row.get("date")) and same_quantity(kind, row):
                found[_day(row["date"])] = row
    return found


def daily_window(last, today, overlap=OVERLAP, span=SPAN):
    """(start, end): from `overlap` days before the last saved day to yesterday, at most `span` days.

    None when the last saved day is yesterday or later, since there is nothing new to ask for.
    """
    yesterday = datetime.strptime(today, "%Y-%m-%d").date() - timedelta(days=1)
    last_day = datetime.strptime(last, "%Y-%m-%d").date()
    if last_day >= yesterday:
        return None
    start = last_day - timedelta(days=overlap)
    end = min(yesterday, start + timedelta(days=span - 1))
    return start.isoformat(), end.isoformat()


def fetch_daily(series, currency, extra, start, end, getter=None):
    """Every row of one series from start to end, both 00:00 UTC and inclusive.

    The query is the one scripts/fetch_window.py sent: full ISO bounds (a bare date returns 400), resolution 1d,
    pages of LIMIT rows. The body is read as fetch_window.py reads it, {"data": {"items": [...]}} or the same
    without "data"; a body without an items list is refused.
    """
    getter = getter or rate_budget.get_json
    secret = key()
    headers = {"apikey": secret, "X-API-Key": secret, "User-Agent": "Mozilla/5.0"}
    rows, page = [], 1
    while True:
        params = urllib.parse.urlencode({
            "series": series, "currency": currency, **extra, "resolution": "1d",
            "start": f"{start}T00:00:00Z", "end": f"{end}T00:00:00Z", "limit": LIMIT, "page": page,
        })
        body = getter(f"{V2}?{params}", headers, timeout=90, allowance="laevitas")
        data = body.get("data", body) if isinstance(body, dict) else None
        items = data.get("items") if isinstance(data, dict) else None
        if not isinstance(items, list):
            raise Refused("the response has no items list")
        rows.extend(items)
        meta = data.get("meta")
        try:
            pages = int((meta if isinstance(meta, dict) else {}).get("total_pages") or 1)
        except (TypeError, ValueError):
            pages = 1
        if not items or page >= pages:
            return rows
        if page >= MAX_PAGES:
            raise Refused(f"the response runs past {MAX_PAGES} pages")
        page += 1


def _close(a, b):
    diff = abs(a - b)
    return diff <= ABS_TOL or diff <= REL_TOL * max(abs(a), abs(b))


def rows_agree(kind, new, old):
    """True when the two rows share at least one value and every shared value agrees within the tolerance.

    Funding compares the three values the readers use; a basis or vol row compares every venue or lookback both
    carry, so a venue missing on one side is not a disagreement.
    """
    keys = FUNDING_KEYS if kind == "funding" else set(_numeric_keys(new)) & set(_numeric_keys(old))
    shared = [k for k in keys if _number(new.get(k)) and _number(old.get(k))]
    return bool(shared) and all(_close(new[k], old[k]) for k in shared)


def check_page(kind, rows, saved, start, end):
    """(rows by day inside the window, overlap days, days that agree), or Refused with the reason.

    Every row is an object with an integer millisecond date at 00:00 UTC and numbers for values (a null is a venue
    that did not report that day, as the vendor documents, and a row with no number at all is a day the vendor has
    nothing for, left out); its keys are the kind's (venue names, lookback days, or the three funding values); the
    page has keys in common with the last 30 saved days; and on the days both the page and the saved rows of the
    same quantity have, the values agree within ABS_TOL or REL_TOL on at least AGREE of at least MIN_OVERLAP days.
    There is no band around a median: the real BTC basis fell from 4.8 to 2.0 between 2026-11-28 and 12-16, and
    that must not stop the series.
    """
    if not rows:
        raise Refused("the vendor returned no rows")
    page = {}
    for row in rows:
        if not isinstance(row, dict):
            raise Refused("a row is not an object")
        stamp = row.get("date")
        if not isinstance(stamp, int) or isinstance(stamp, bool) or stamp < 10_000_000_000 or stamp % DAY_MS:
            raise Refused(f"a row date is not a millisecond stamp at 00:00 UTC ({str(stamp)[:20]})")
        values = {k: v for k, v in row.items() if k != "date"}
        bad = sorted(str(k) for k, v in values.items() if v is not None and not _number(v))
        if bad:
            raise Refused(f"the value under {bad[0][:20]} on {_day(stamp)} is not a number")
        if not any(_number(v) for v in values.values()):
            continue  # the vendor has nothing that day: a gap, never written, so it cannot blank a saved day
        if kind == "venue" and not all(str(k).isalpha() for k in values):
            raise Refused(f"keys are not venue names ({', '.join(sorted(map(str, values))[:4])[:60]})")
        if kind == "lookback" and not all(str(k).isdigit() for k in values):
            raise Refused(f"keys are not lookback days ({', '.join(sorted(map(str, values))[:4])[:60]})")
        if kind == "funding" and not all(_number(row.get(k)) for k in FUNDING_KEYS):
            raise Refused(f"the row for {_day(stamp)} lacks funding, funding_c or funding_u")
        day = _day(stamp)
        if start <= day <= end:
            page[day] = row
    if not page:
        raise Refused(f"no row inside {start}..{end}")
    known = {k for day in sorted(saved)[-30:] for k in _numeric_keys(saved[day])}
    if not {k for row in page.values() for k in _numeric_keys(row)} & known:
        raise Refused("no key in common with the last 30 saved days")
    both = sorted(set(page) & set(saved))
    agree = sum(1 for day in both if rows_agree(kind, page[day], saved[day]))
    if len(both) < MIN_OVERLAP:
        raise Refused(f"{len(both)} days overlap the saved rows, {MIN_OVERLAP} needed")
    if agree < AGREE * len(both):
        raise Refused(f"{agree} of {len(both)} overlap days agree with the saved rows, {AGREE:.0%} needed")
    return page, len(both), agree


def write_daily(stem, page):
    """Merge the page into data/raw/<stem>_v.json by day and replace the file atomically.

    The page wins a day the file already has. tmp, flushed and synced, then renamed, so a full disk or a kill
    leaves the old file. The older files of the stem are never touched.
    """
    path = os.path.join(STORE, f"{stem}_v.json")
    have = {}
    if os.path.exists(path):
        try:
            with open(path) as fh:
                old = json.load(fh)
        except (OSError, json.JSONDecodeError):
            old = None
        if not isinstance(old, list):
            raise Refused(f"{stem}_v.json is unreadable or not a list and is left as it is")
        for row in old:
            if isinstance(row, dict) and _number(row.get("date")):
                have[_day(row["date"])] = row
    have.update(page)
    tmp = path + ".tmp"
    with open(tmp, "w") as fh:
        json.dump([have[day] for day in sorted(have)], fh)
        fh.flush()
        os.fsync(fh.fileno())
    os.replace(tmp, path)
    return path


def produce(today, getter=None):
    """Extend each DAILY series. Returns per stem the window asked for and what came of it.

    A series with nothing new is current and costs no request. A page that fails the guard is refused and a
    request that fails is an error; either way nothing is written for that series and the others go on.
    """
    os.makedirs(STORE, exist_ok=True)
    out = {}
    for stem, series, currency, extra, kind in DAILY:
        saved = saved_daily(stem, kind)
        if not saved:
            out[stem] = {"refused": "no saved rows of this quantity to continue from"}
            continue
        last = max(saved)
        window = daily_window(last, today)
        if window is None:
            out[stem] = {"saved_last": last, "current": True}
            continue
        start, end = window
        got = {"window": [start, end], "saved_last": last}
        try:
            page, overlap, agree = check_page(kind, fetch_daily(series, currency, extra, start, end, getter),
                                              saved, start, end)
            write_daily(stem, page)
            got.update(overlap=overlap, agree=agree, rows=len(page), last=max(page),
                       new=sum(1 for day in page if day > last))
        except Refused as exc:
            got["refused"] = str(exc)
        except Exception as exc:  # noqa: BLE001 - one failed request does not stop the other series
            got["error"] = f"{type(exc).__name__}: {exc}"[:200]
        out[stem] = got
    return out


def exit_code(daily):
    """1 when a request failed, which recover retries once; else 3 when a guard refused a page, a FAIL recover
    does not retry because the same rows come back; else 0."""
    if any(got.get("error") for got in daily.values()):
        return 1
    if any(got.get("refused") for got in daily.values()):
        return GUARD_EXIT
    return 0


def daily_lines(daily):
    """One line per series that wrote nothing, naming it and the reason, then one SUMMARY line for recover."""
    lines = [f"{stem}: {got.get('refused') or 'request failed, ' + got['error']}, nothing written"
             for stem, got in daily.items() if got.get("refused") or got.get("error")]
    parts = []
    for stem, got in daily.items():
        if got.get("refused"):
            parts.append(f"{stem} refused")
        elif got.get("error"):
            parts.append(f"{stem} request failed")
        elif got.get("current"):
            parts.append(f"{stem} current {got['saved_last']}")
        else:
            parts.append(f"{stem} to {got['last']} (+{got['new']})")
    return lines + ["SUMMARY laevitas daily: " + ", ".join(parts)]


def record(today, filled, writer=None, daily=None):
    """Write the refill result where the scheduler cannot overwrite it.

    The name is l10_refresh, not laevitas_refresh: the scheduler writes its
    own record at results/<date>_laevitas_refresh.json and used to erase this
    one. writer is the results writer; the test passes its own so it can fail
    when the name or the payload is wrong. daily is what produce() did for
    the six daily series.
    """
    writer = writer or write_result
    payload = {"date": today, "filled": filled, "refilled": sorted(k for k, v in filled.items() if v)}
    if daily is not None:
        payload["daily"] = daily
    return writer("l10_refresh", payload, inputs=["data/raw"])


def main(getter=None, writer=None, today=None):
    """Refill the option series, extend the daily ones, record both. Returns the exit code (see exit_code)."""
    today = today or datetime.now(timezone.utc).strftime("%Y-%m-%d")
    result = refill(today, getter)
    daily = produce(today, getter)
    path = record(today, result, writer, daily=daily)
    print(json.dumps({"date": today, "gaps": {k: v for k, v in result.items() if v}, "wrote": path}))
    for line in daily_lines(daily):
        print(line)
    return exit_code(daily)


if __name__ == "__main__":
    sys.exit(main())
