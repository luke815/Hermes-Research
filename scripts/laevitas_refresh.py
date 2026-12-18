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
exits 3, which recover records as a FAIL and does not retry. A day that
already has a saved row of the same quantity is never rewritten: the producer
writes only days that had none, and every such day at or before the last
saved one, or that held another quantity, is named in the record.

The option refill and the daily series run on their own: a failed option
request does not stop the daily series. The record of a day keeps what each
run that asked the vendor for something did, so a later run that finds every
series current does not erase it.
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


def level(kind, row):
    """The value the loaders show for one row: the funding rate, or the mean of the venues or lookbacks."""
    if kind == "funding":
        return row.get("funding") if _number(row.get("funding")) else None
    values = [row[k] for k in _numeric_keys(row)]
    return sum(values) / len(values) if values else None


def _stem_rows(stem):
    """Every dated row of the stem's daily files, the producer's own <stem>_v.json last.

    The _p<n> and _t<n> files are hourly windows and are left out, as the loaders leave them out.
    """
    if not os.path.isdir(STORE):
        return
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
            if isinstance(row, dict) and _number(row.get("date")):
                yield _day(row["date"]), row


def saved_daily(stem, kind):
    """Saved rows of the same quantity, one per UTC day, across every file of the stem.

    The producer's own <stem>_v.json is read last, so its row is the one kept for a day an older file also has.
    """
    return {day: row for day, row in _stem_rows(stem) if same_quantity(kind, row)}


def other_daily(stem, kind):
    """Days on which a file of the stem holds a row of another quantity, with the value the loaders took from it
    before N10 (the basis tenor curve of 2026-11-05..11-28: the mean of its tenors)."""
    return {day: level(kind, row) for day, row in _stem_rows(stem) if not same_quantity(kind, row)}


def daily_window(last, today, overlap=OVERLAP, span=SPAN, reach=None):
    """(start, end): from `overlap` days before the last saved day to yesterday, at most `span` days.

    reach is the MIN_OVERLAP-th latest saved day. When it is earlier, the window starts there instead, so it holds
    enough saved days for the guard when the last saved day stands alone after a gap; never so early that the
    window ends before the day after the last saved day.
    None when the last saved day is yesterday or later, since there is nothing new to ask for.
    """
    yesterday = datetime.strptime(today, "%Y-%m-%d").date() - timedelta(days=1)
    last_day = datetime.strptime(last, "%Y-%m-%d").date()
    if last_day >= yesterday:
        return None
    start = last_day - timedelta(days=overlap)
    if reach is not None:
        earliest = last_day - timedelta(days=span - 2)
        start = min(start, max(datetime.strptime(reach, "%Y-%m-%d").date(), earliest))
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
    """True when the two rows give the loaders the same value, each value within the tolerance.

    A basis or vol row must carry numbers for the same venues or lookbacks, since the loaders take their mean: a
    venue present on one side only moves the mean and is a disagreement. Funding needs the funding rate on both
    sides, and funding_c and funding_u agree wherever both carry them.
    """
    if kind == "funding":
        if not (_number(new.get("funding")) and _number(old.get("funding"))):
            return False
        keys = [k for k in FUNDING_KEYS if _number(new.get(k)) and _number(old.get(k))]
    else:
        keys = set(_numeric_keys(new))
        if not keys or keys != set(_numeric_keys(old)):
            return False
    return all(_close(new[k], old[k]) for k in keys)


def check_page(kind, rows, saved, start, end):
    """(rows by day inside the window, overlap days, overlap days that disagree), or Refused with the reason.

    Every row is an object with an integer millisecond date at 00:00 UTC and numbers for values (a null is a venue
    that did not report that day, as the vendor documents, and a row with no number at all is a day the vendor has
    nothing for, left out); its keys are the kind's (venue names, lookback days, or the three funding values); the
    page has keys in common with the last 30 saved days; and on the days both the page and the saved rows of the
    same quantity have, the rows agree (rows_agree: the same venues or lookbacks, each value within ABS_TOL or
    REL_TOL) on at least AGREE of at least MIN_OVERLAP days. An overlap day that disagrees is returned so that
    produce() keeps the saved row and names the day. There is no band around a median: the real BTC basis fell
    from 4.8 to 2.0 between 2026-11-28 and 12-16, and that must not stop the series.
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
    differ = [day for day in both if not rows_agree(kind, page[day], saved[day])]
    agree = len(both) - len(differ)
    if len(both) < MIN_OVERLAP:
        raise Refused(f"{len(both)} days overlap the saved rows, {MIN_OVERLAP} needed")
    if agree < AGREE * len(both):
        raise Refused(f"{agree} of {len(both)} overlap days agree with the saved rows, {AGREE:.0%} needed")
    return page, both, differ


def write_daily(stem, page):
    """Merge the rows into data/raw/<stem>_v.json by day and replace the file atomically.

    produce() passes only days with no saved row of the same quantity, so nothing in the file is replaced.
    tmp, flushed and synced, then renamed, so a full disk or a kill leaves the old file. The older files of the
    stem are never touched.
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
    for day, row in page.items():
        have.setdefault(day, row)  # a day the file has stays as it is
    tmp = path + ".tmp"
    with open(tmp, "w") as fh:
        json.dump([have[day] for day in sorted(have)], fh)
        fh.flush()
        os.fsync(fh.fileno())
    os.replace(tmp, path)
    return path


def _levels(kind, row):
    value = level(kind, row)
    return None if value is None else round(value, 6)


def produce(today, getter=None):
    """Extend each DAILY series. Returns per stem the window asked for and what came of it.

    Only days with no saved row of the same quantity are written: the days after the last saved one, and before it
    a day that was empty or held another quantity. A saved day is never rewritten, so the overlap days only test
    the page. What each series reports, beside the window and the counts:
      restated: written days on which an older file holds another quantity, with the value the loaders took from it
                (old) and the new one, as the loaders read them: the basis tenor-curve days 2026-11-05..11-28.
      filled:   written days at or before the last saved day that had no row at all.
      kept:     overlap days the vendor now reports differently (inside the share the guard allows); the saved row
                stays, and the saved and vendor values are given.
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
        recent = sorted(saved)[-MIN_OVERLAP:]
        window = daily_window(last, today, reach=recent[0])
        if window is None:
            out[stem] = {"saved_last": last, "current": True}
            continue
        start, end = window
        got = {"window": [start, end], "saved_last": last}
        try:
            page, both, differ = check_page(kind, fetch_daily(series, currency, extra, start, end, getter),
                                            saved, start, end)
            fresh = {day: row for day, row in page.items() if day not in saved}
            other = other_daily(stem, kind)
            if fresh:
                write_daily(stem, fresh)
            restated = [{"date": day, "old": round(other[day], 6), "new": _levels(kind, fresh[day])}
                        for day in sorted(fresh) if other.get(day) is not None]
            got.update(overlap=len(both), agree=len(both) - len(differ), rows=len(fresh),
                       last=max([last, *fresh]), new=sum(1 for day in fresh if day > last), restated=restated,
                       filled=[day for day in sorted(fresh) if day <= last and other.get(day) is None],
                       kept=[{"date": day, "saved": _levels(kind, saved[day]), "vendor": _levels(kind, page[day])}
                             for day in differ])
        except Refused as exc:
            got["refused"] = str(exc)
        except Exception as exc:  # noqa: BLE001 - one failed request does not stop the other series
            got["error"] = f"{type(exc).__name__}: {exc}"[:200]
        out[stem] = got
    return out


def exit_code(daily, refill_error=None):
    """1 when a request failed (an option series or a daily one), which recover retries once; else 3 when a guard
    refused a page, a FAIL recover does not retry because the same rows come back; else 0."""
    if refill_error or any(got.get("error") for got in daily.values()):
        return 1
    if any(got.get("refused") for got in daily.values()):
        return GUARD_EXIT
    return 0


def _span_text(days):
    return days[0] if len(days) == 1 else f"{days[0]}..{days[-1]}"


def daily_lines(daily):
    """A line per series that changed saved history or kept a saved row over the vendor's, then a line per series
    that wrote nothing, naming it and the reason, then one SUMMARY line for recover (which shows the SUMMARY and the
    two lines before it)."""
    notes, failed, parts = [], [], []
    for stem, got in daily.items():
        if got.get("refused") or got.get("error"):
            failed.append(f"{stem}: {got.get('refused') or 'request failed, ' + got['error']}, nothing written")
            parts.append(f"{stem} refused" if got.get("refused") else f"{stem} request failed")
            continue
        if got.get("current"):
            parts.append(f"{stem} current {got['saved_last']}")
            continue
        restated, filled, kept = got.get("restated") or [], got.get("filled") or [], got.get("kept") or []
        if restated:
            moves = [row["new"] - row["old"] for row in restated if row["new"] is not None]
            moved = f", new minus old {min(moves):+.4f} to {max(moves):+.4f}" if moves else ""
            notes.append(f"{stem}: restated {len(restated)} days that held another quantity, "
                         f"{_span_text([row['date'] for row in restated])}{moved}")
        if filled:
            notes.append(f"{stem}: filled {len(filled)} days that had no row, at or before {got['saved_last']}: "
                         + ", ".join(filled[:10]) + (" ..." if len(filled) > 10 else ""))
        if kept:
            notes.append(f"{stem}: kept the saved row on {len(kept)} overlap days the vendor now reports differently: "
                         + ", ".join(f"{row['date']} saved {row['saved']} vendor {row['vendor']}" for row in kept[:5])
                         + (" ..." if len(kept) > 5 else ""))
        extra = "".join(f", {len(items)} {name}" for name, items in
                        (("restated", restated), ("filled", filled), ("kept", kept)) if items)
        parts.append(f"{stem} to {got['last']} (+{got['new']}{extra})")
    return notes + failed + ["SUMMARY laevitas daily: " + ", ".join(parts)]


def did_something(filled, daily, refill_error=None):
    """Whether this run filled, wrote, refused or failed anything: a run that found everything current did not."""
    return bool(refill_error or any(filled.values()) or any(not got.get("current") for got in (daily or {}).values()))


def earlier_record(today, root=ROOT):
    """The payload of today's results/<date>_l10_refresh.json, or None when there is none or it cannot be read."""
    try:
        with open(os.path.join(root, "results", f"{today}_l10_refresh.json")) as fh:
            payload = json.load(fh)
    except (OSError, json.JSONDecodeError):
        return None
    if not isinstance(payload, dict):
        return None
    return {k: v for k, v in payload.items() if k != "provenance"}


def record(today, filled, writer=None, daily=None, refill_error=None, earlier=None, code=None):
    """Write the refill result where the scheduler cannot overwrite it. Returns the path, or None when not written.

    The name is l10_refresh, not laevitas_refresh: the scheduler writes its
    own record at results/<date>_laevitas_refresh.json and used to erase this
    one. writer is the results writer; the test passes its own so it can fail
    when the name or the payload is wrong. daily is what produce() did for
    the six daily series.

    The 05:37 slot and recover's laevitas step both run every day and write
    the same file, so the record of the day is merged, never replaced: earlier
    is the payload already written today (earlier_record). filled is the union
    of every run's days; daily keeps, per series, the last entry of a run that
    asked the vendor for it, so a later run that finds it current does not
    erase what an earlier one wrote, restated or kept; runs lists each run that
    did something, in full. A run that did nothing (everything current, no
    error) does not rewrite a record that already exists.
    """
    writer = writer or write_result
    if earlier is not None and not did_something(filled, daily, refill_error):
        return None
    earlier = earlier or {}
    merged = {stem: list(days) for stem, days in (earlier.get("filled") or {}).items()}
    for stem, days in filled.items():
        merged[stem] = sorted(set(merged.get(stem, [])) | set(days))
    payload = {"date": today, "filled": merged, "refilled": sorted(k for k, v in merged.items() if v)}
    if daily is not None:
        entries = dict(earlier.get("daily") or {})
        for stem, got in daily.items():
            if not got.get("current") or stem not in entries:
                entries[stem] = got
        payload["daily"] = entries
    run = {"at": datetime.now(timezone.utc).strftime("%H:%M:%SZ"), "exit": code,
           "filled": {stem: days for stem, days in filled.items() if days},
           "daily": {stem: got for stem, got in (daily or {}).items() if not got.get("current")}}
    if refill_error:
        run["refill_error"] = refill_error
        payload["refill_error"] = refill_error
    payload["runs"] = list(earlier.get("runs") or []) + [run]
    return writer("l10_refresh", payload, inputs=["data/raw"])


def main(getter=None, writer=None, today=None, reader=None):
    """Refill the option series, extend the daily ones, record both. Returns the exit code (see exit_code).

    A failed option request is caught, printed and recorded, and the daily series still run: before, it stopped
    the run before them, so a v1 outage would have frozen basis, funding and vol again. reader gives the record
    already written today (earlier_record; the test passes its own).
    """
    today = today or datetime.now(timezone.utc).strftime("%Y-%m-%d")
    refill_error = None
    try:
        result = refill(today, getter)
    except Exception as exc:  # noqa: BLE001 - the daily series do not depend on the option routes
        result, refill_error = {}, f"{type(exc).__name__}: {exc}"[:200]
    daily = produce(today, getter)
    code = exit_code(daily, refill_error)
    path = record(today, result, writer, daily=daily, refill_error=refill_error,
                  earlier=(reader or earlier_record)(today), code=code)
    line = {"date": today, "gaps": {k: v for k, v in result.items() if v}, "wrote": path}
    if refill_error:
        line["refill_error"] = refill_error
    print(json.dumps(line))
    lines = daily_lines(daily)
    if refill_error:  # next to the SUMMARY, which recover shows with the two lines before it
        lines.insert(-1, f"option refill: request failed, {refill_error}; the daily series still ran")
    for text in lines:
        print(text)
    return code


if __name__ == "__main__":
    sys.exit(main())
