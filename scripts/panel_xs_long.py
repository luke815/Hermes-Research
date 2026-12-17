"""Build data/panel_xs_long: every USDT perp Binance ever listed, daily, from its first day, the dead ones included.

Why a second store: the live names of data/panel_xs start around 2022-10-06 (one 1,500-bar call, 2026-11) and the names
that stopped before then are whole, so its early years hold dead names without the survivors. This one is built beside
it. data/panel_xs, the boards and past results are read at most, never written.

Which contracts: the folders of Binance's public archive (data.binance.vision, where a settled contract's files stay)
together with the perps in exchangeInfo. Both listings are checked against the last run's and against
data/binance_symbols.txt; a listing that lost names is refused and the last one kept.

Where a day comes from, in this order (column source):
  m  the monthly archive file, checked against Binance's published sha256
  d  the daily archive file, same check, for days the monthly files lack. Binance rebuilds a monthly file from what it
     serves now: BNXUSDT-1d-2023-02.zip holds only the new contract's days from the 22nd, and the old one's February is
     left in the daily files. Also for the last days of a contract the API no longer serves, because it left exchangeInfo
     or its symbol has a new contract: its archive is listed again in each round until a month and a half after its end
  a  the API, for days no archive file has: 2019 (the archive starts on 2020-01-01) and the days since the last month
     the archive has. When a month's file appears, its rows replace the API's
Funding is the sum of the UTC day's settlements, a fraction per day: regime_tester.panel_integrity.sum_funding, the
quantity data/panel_xs holds, from the archive's fundingRate files and the API's fundingRate. A bar belongs to the UTC
day it opens on; a bar that does not open at 00:00 UTC, opens outside its file's month or repeats a day refuses the
name. Today's open bar is never asked for.

regime_tester/panel_long.py has the rules for lives (a symbol settled and listed again is two files), redenominations,
renames, the flat bars after a settlement, and which life the exchange's type and dates belong to. The census keeps the
row of a contract whose symbol was given to a new one, so its type stays known.

Check against data/panel_xs, per name, where both have a traded day: the closes must be within CLOSE_TOL (0.01%). More
than 1% of the days apart (and more than one day) refuses the name: its file goes to refused/ and not into the store,
its index row says why, and check_panel_long.py fails until it is settled. Funding sums are compared and counted, not
refused: data/panel_xs's own sums for stopped names come from older pulls.

What stands refused is in ops/panel_xs_long_refused.json: the names the index has as refused, and 'round' while a new
round cannot start (a short listing, a nearly full disk). Every run exits 3 while something stands there, an idle one
and one that goes on with the round past the name included. The scheduler's health check reads a job's last record, so a
clean exit would post the refusal as cleared an hour later; it names each from that file.

Runs: a round brings every contract to one day (the target). The scheduler starts this every hour at :45 for at most 7
minutes, outside 05-07 UTC, until the round is done; the next round starts a week later, so a run in between reads one
small file and stops. Resumable at any file: what was fetched is in parts/. Archive requests are spaced ARCHIVE_PER_SEC
(4 a second) and have their own allowance, as the API calls have (40 a minute), so no other pull waits for them.
First round, estimated on 2026-12-17 from 600,000 contract days: about 85,000 archive requests and 2,000 API calls, 3 to
5 days of runs, about 150 MB on disk. A later round: about 1,500 API calls, and once a month 6,000 archive requests.

Files in data/panel_xs_long (none of them in git):
  binance_<id>.csv   date, close, high, low, volume_base, volume_usd, funding_rate, funding_count,
                     funding_interval_hours, partial, source
  index.csv          one row per contract life: dates, alive or not, holes, agreement with panel_xs, the file's sha256
  census.json        every contract known, with the exchange's dates and status, and when it was asked
  meta.json          the round: its target, what is done, the last completed target (a study may use data up to it)
  parts/<SYMBOL>.json  the rows as fetched, with each archive file's sha256
  refused/           what was built for a name that failed a check

Usage: sh scripts/py scripts/panel_xs_long.py [--max-seconds N] [--symbols A,B] [--redo A,B] [--report]
  --max-seconds   start nothing new after N seconds
  --symbols       only these (a pilot); the round stays open for the rest
  --redo          forget what was fetched for these and fetch it again
  --report        print the coverage by year from the index; no network, no write
Prints one line per refused name, then a SUMMARY line, last.
Exit 0: the round is done, or nothing is due. 75: work left, another run holds the lock, or the vendor stopped the run.
3: a listing or a name was refused, in this run or an earlier one, and still is (post the REFUSED lines); the round goes
on all the same. 1: the record could not be written.
"""

import argparse
import concurrent.futures
import csv
import fcntl
import hashlib
import http.client
import io
import json
import math
import os
import shutil
import sys
import threading
import time
import urllib.error
import xml.etree.ElementTree as ET
import zipfile
from datetime import datetime, timedelta, timezone
from urllib.parse import quote

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import append_panel_xs as ap  # noqa: E402  (also puts the box's user site on the path, for pandas)
import data_guard  # noqa: E402
import rate_budget  # noqa: E402
import universe_refresh as ur  # noqa: E402
from binance_prices import BUCKET, NS  # noqa: E402
from funding_sum import _hours  # noqa: E402
from rate_budget import BudgetStop  # noqa: E402
from universe_rank import is_crypto  # noqa: E402

import pandas as pd  # noqa: E402

from regime_tester import panel_long as pl  # noqa: E402
from regime_tester.panel_integrity import sum_funding  # noqa: E402

KLINES_M = "data/futures/um/monthly/klines/"
KLINES_D = "data/futures/um/daily/klines/"
FUNDING_M = "data/futures/um/monthly/fundingRate/"
KNOWN = os.path.join(ROOT, "data", "binance_symbols.txt")  # the archive's names on 2026-11-17, all of them
LOCK = os.path.join(ROOT, "ops", "locks", "panel_xs_long.lock")
REFUSED_STATE = os.path.join(ROOT, "ops", "panel_xs_long_refused.json")  # box state, gitignored; the scheduler reads it

ROUND_DAYS = 7  # a new round starts when the last target is this many days behind yesterday
ARCHIVE_PER_SEC = 4
WORKERS = 6
CHUNK = 24  # archive files asked together; the time box is looked at between chunks
MONTH_READY = 5  # the day of the month from which the last month's archive files are looked for
FINAL_DAYS = 45  # a contract that ended this long before its listing was read has all its files
ARCHIVE_LAG = 3  # days after which a day's file is in the archive for sure; most come the next morning
API_DAYS = 1000  # days one kline range asks for
FUNDING_DAYS = 120
FUNDING_URL = "https://fapi.binance.com/fapi/v1/fundingRate"
FUNDING_PAGE = 500  # a shorter page is the last one: the endpoint may answer 500 rows when 1,000 are asked (funding_sum.py)
BREAK_AFTER = 5  # failed requests in a row that end the run
FAIL_DAYS = 3  # days a listed file may be missing or fail its checksum before the name is refused over it
MAX_MEMBER = 20_000_000  # bytes an archive member may unpack to; a month of hourly settlements is under 50 KB
MIN_FREE = 2_000_000_000  # the disk filled on 2026-11-29: do not start under 2 GB free
CLOSE_TOL = 1e-4
CLOSE_SHARE = 0.01
FUNDING_TOL = 1e-7
SAVE_EVERY = 20
SHOW = 10


class Stop(Exception):
    """End the run here: the time is up or the vendor said stop. What was fetched is kept."""


class BadFile(Exception):
    """An archive file whose content is not what its name says."""


class Mismatch(Exception):
    """An archive file that does not match the checksum published beside it."""


class Refused(Exception):
    """A listing that cannot be trusted: nothing is taken from it."""


TROUBLE = (OSError, http.client.HTTPException, ET.ParseError)  # what a request that failed raises


def store(*parts):
    return os.path.join(pl.STORE, *parts)


# ---------------------------------------------------------------- requests
class Net:
    """The run's requests: the clock, the spacing and the count, and one retry for a failure that may pass."""

    def __init__(self, getter=None, max_seconds=None, clock=None, sleep=None):
        self.getter = getter or (lambda url, timeout, allowance: rate_budget.get(url, timeout=timeout, allowance=allowance))
        self.spacing = 0 if getter else 1 / ARCHIVE_PER_SEC
        self.clock, self.sleep = clock or time.monotonic, sleep or time.sleep
        self.started, self.max_seconds = self.clock(), max_seconds
        self.lock, self.next_at = threading.Lock(), 0.0
        self.archive_calls = self.api_calls = self.files = self.in_row = 0

    def check_time(self):
        if self.max_seconds is not None and self.clock() - self.started >= self.max_seconds:
            raise Stop(f"time budget {self.max_seconds:g}s reached")

    def archive(self, url, timeout=60):
        for attempt in (1, 2):
            with self.lock:
                wait = self.next_at - self.clock()
                self.next_at = max(self.next_at, self.clock()) + self.spacing
                self.archive_calls += 1
            if wait > 0:
                self.sleep(wait)
            try:
                return self.getter(url, timeout, "archive")
            except BudgetStop:
                raise
            except Exception as exc:  # noqa: BLE001 - a 404 is an answer; anything else gets one more try
                if attempt == 2 or (isinstance(exc, urllib.error.HTTPError) and exc.code in (403, 404)):
                    raise

    def api(self, url, timeout=30):
        with self.lock:
            self.api_calls += 1
        return self.getter(url, timeout, "long_store")

    def outcome(self, failed, what=""):
        """Count failures in a row over the whole run; BREAK_AFTER of them mean the vendor, not one file."""
        self.in_row = self.in_row + 1 if failed else 0
        if self.in_row >= BREAK_AFTER:
            raise Stop(f"{self.in_row} failed requests in a row, last: {what}"[:160])


def list_keys(prefix, net, delimiter="", until=None):
    """(object keys, folders) under prefix in the archive bucket, every page. until: stop once a key's day is past it."""
    keys, folders, marker = [], [], ""
    while True:
        query = "prefix=" + quote(prefix, safe="/") + "&max-keys=1000"
        if delimiter:
            query += "&delimiter=" + quote(delimiter, safe="/")
        if marker:
            query += "&marker=" + quote(marker, safe="/")
        root = ET.fromstring(net.archive(f"{BUCKET}?{query}"))
        page = [k.text or "" for k in root.findall("s3:Contents/s3:Key", NS)]
        groups = [p.text or "" for p in root.findall("s3:CommonPrefixes/s3:Prefix", NS)]
        keys += [k for k in page if k.endswith(".zip")]
        folders += groups
        if root.findtext("s3:IsTruncated", default="false", namespaces=NS) != "true":
            return keys, folders
        if until and page and page[-1].rsplit("-1d-", 1)[-1][:10] > until:
            return keys, folders
        last = root.findtext("s3:NextMarker", default="", namespaces=NS) or max([*page, *groups], default="")
        if not last or last <= marker:
            raise Refused(f"a truncated archive listing without a next page under {prefix}")
        marker = last


def when_of(key):
    """'2023-02' or '2023-02-07' from an archive file name."""
    stem = key.rsplit("/", 1)[-1][:-len(".zip")]
    return stem.rsplit("-1d-", 1)[-1] if "-1d-" in stem else stem.rsplit("-fundingRate-", 1)[-1]


def read_zip(key, net):
    """(text of the archive file, its sha256) once it matches the checksum Binance publishes beside it."""
    url = f"{BUCKET}/{quote(key, safe='/')}"
    blob = net.archive(url)
    stated = net.archive(url + ".CHECKSUM").decode("ascii", "replace").split()
    digest = hashlib.sha256(blob).hexdigest()
    if not stated or stated[0] != digest:
        raise Mismatch("the file does not match its published checksum")
    with zipfile.ZipFile(io.BytesIO(blob)) as archive:
        members = archive.infolist()
        if len(members) != 1 or members[0].file_size > MAX_MEMBER:
            raise BadFile(f"{len(members)} members, {sum(m.file_size for m in members)} bytes")
        return archive.read(members[0]).decode("utf-8"), digest


def _stamp(text):
    """Epoch milliseconds. Binance's spot archive went to microseconds in 2025; should futures follow, it still reads."""
    stamp = int(text)
    return stamp // 1000 if stamp > 100_000_000_000_000 else stamp


def _utc_day(stamp):
    return datetime.fromtimestamp(stamp / 1000, timezone.utc).strftime("%Y-%m-%d")


def parse_klines(text, when, source):
    """{day: [close, high, low, volume_base, volume_usd, source]} from one daily-kline file, or BadFile."""
    out = {}
    for line in text.strip().splitlines():
        if line.startswith("open_time"):
            continue
        cell = line.split(",")
        try:
            opened = _stamp(cell[0])
            high, low, close, base, usd = float(cell[2]), float(cell[3]), float(cell[4]), float(cell[5]), float(cell[7])
        except (ValueError, IndexError):
            raise BadFile(f"a row is not a kline: {line[:60]}") from None
        day = _utc_day(opened)
        if opened % ap.DAY_MS:
            raise BadFile(f"a daily bar opens at {datetime.fromtimestamp(opened / 1000, timezone.utc):%Y-%m-%d %H:%M}, "
                          "not at 00:00 UTC")
        if not day.startswith(when):
            raise BadFile(f"a bar of {day} in the file of {when}")
        if day in out:
            raise BadFile(f"{day} twice")
        if base == 0 and usd == 0 and close == 0:
            continue  # no trade and no price: not a bar
        if not (0 < low <= close <= high < float("inf") and 0 <= base < float("inf") and 0 <= usd < float("inf")):
            raise BadFile(f"the bar of {day} is not a price bar: {line[:80]}")
        out[day] = [close, high, low, base, usd, source]
    return out


def parse_funding(text, when, source):
    """{day: [sum of the day's settlements, count, interval hours, source]} from one fundingRate file, or BadFile."""
    prints, hours = [], {}
    for line in text.strip().splitlines():
        if line.startswith("calc_time"):
            continue
        cell = line.split(",")
        try:
            stamp, interval = _stamp(cell[0]), int(float(cell[1]))
            rate = float(cell[2]) if cell[2].strip() else None  # a blank is not a zero: left out, as funding_sum does
        except (ValueError, IndexError):
            raise BadFile(f"a row is not a settlement: {line[:60]}") from None
        day = _utc_day(stamp)
        if not day.startswith(when) or (rate is not None and not math.isfinite(rate)):
            raise BadFile(f"a settlement of {day} in the file of {when}: {line[:60]}")
        if rate is None:
            continue
        prints.append((stamp, rate))
        hours[day] = interval  # the file is in time order: the day's last settlement names the interval
    return {day: [got["funding_rate"], got["funding_count"], hours[day], source]
            for day, got in sum_funding(sorted(prints), 8).items()}


# ---------------------------------------------------------------- which contracts
def load_json(path, default):
    try:
        with open(path, encoding="utf-8") as handle:
            value = json.load(handle)
    except (OSError, ValueError):
        return default
    return value if isinstance(value, type(default)) else default


def save_json(path, value):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    data_guard.write_atomic(path, lambda handle: json.dump(value, handle, separators=(",", ":"), ensure_ascii=False,
                                                           allow_nan=False))


def known_names():
    try:
        with open(KNOWN, encoding="utf-8") as handle:
            return {name for name in handle.read().split() if ur.NAME.match(name)}
    except OSError:
        return set()


def take_census(net, old, now):
    """Every contract known: the archive's folders, exchangeInfo and the census before. Refused when a listing is short."""
    archived = set()
    for prefix in (KLINES_D, KLINES_M):
        _keys, folders = list_keys(prefix, net, delimiter="/")
        archived |= {name for name in (f.rstrip("/").rsplit("/", 1)[-1] for f in folders) if ur.NAME.match(name)}
    expected = known_names() | {s for s, row in old.get("symbols", {}).items() if row.get("archived")}
    lost = sorted(expected - archived)
    if not archived or len(lost) > max(5, len(expected) // 100):
        raise Refused(f"the archive listing lacks {len(lost)} of the {len(expected)} names it had "
                      f"({' '.join(lost[:5])}...)")
    try:
        listing = ur.fetch_listing(net.api, now)
    except ur.Refused as exc:
        raise Refused(str(exc)) from None
    symbols = {}
    for symbol in sorted(archived | expected | set(listing) | set(old.get("symbols", {}))):
        seen = listing.get(symbol)
        before = old.get("symbols", {}).get(symbol, {})
        row = dict(seen) if seen else {**{k: before.get(k, "") for k in ("contract_type", "underlying_type",
                                                                        "onboard_date", "settle_date")},
                                       "status": "not_listed"}
        earlier = list(before.get("earlier", ()))
        if seen and "" < before.get("onboard_date", "") < seen["onboard_date"] and before["status"] != "PENDING_TRADING":
            earlier.append({**{k: before.get(k, "") for k in ("contract_type", "underlying_type", "onboard_date",
                                                              "settle_date")}, "status": "not_listed"})
        symbols[symbol] = {**row, "archived": symbol in archived, **({"earlier": earlier} if earlier else {})}
    return {"at": now.strftime("%Y-%m-%dT%H:%M:%SZ"), "lost_from_archive": lost, "symbols": symbols}


# ---------------------------------------------------------------- one contract's days
def new_part(symbol):
    return {"symbol": symbol, "listed": None, "months_k": [], "months_f": [], "days_k": [], "klines": {}, "funding": {},
            "files": {}, "failed": {}, "bad": {}, "asked": [], "restated": []}


def month_end(month):
    first_next = (datetime.strptime(month, "%Y-%m") + timedelta(days=32)).replace(day=1)
    return (first_next - timedelta(days=1)).strftime("%Y-%m-%d")


def end_of(seen):
    """The settlement day of a contract that ended, when the exchange still gives it."""
    ended = seen.get("status") in (*ur.ENDED, "not_listed")  # a census keeps the date of a name the listing dropped
    return seen.get("settle_date") if ended and seen.get("settle_date") else None


def served(seen):
    """Whether the API still answers for the symbol: it trades, or it settled and is still in exchangeInfo."""
    return seen.get("status") == "TRADING" or seen.get("status") in ur.ENDED


def needs_listing(part, seen, target, today):
    """The archive is listed once per name; again when a month has ended since whose file this name may have; and again
    in a later round (a listing of this round is dated after its target) while the archive alone may have the last days
    of a contract: one the API does not serve, or one whose symbol was given to a new contract since."""
    listed = part["listed"]
    if not listed:
        return True
    # its last traded day, not its last bar: the archive goes on with flat bars for years
    last = None if served(seen) else max((d for d, row in part["klines"].items() if row[3] > 0), default=None)
    ended = end_of(seen) or last
    if ended and pl.days_between(ended, listed) > FINAL_DAYS:
        return False
    if listed <= target:
        onboard = seen.get("onboard_date")
        given_away = onboard and min(part["klines"], default=onboard) < onboard
        if not served(seen) or (given_away and listed < pl.shift(onboard, ARCHIVE_LAG)):
            return True
    return int(today[8:]) >= MONTH_READY and listed < today[:8] + f"{MONTH_READY:02d}"


def list_contract(symbol, part, seen, net, today):
    end = end_of(seen)
    keys, _ = list_keys(f"{KLINES_M}{symbol}/1d/", net)
    part["months_k"] = [m for m in sorted(map(when_of, keys)) if not end or m <= end[:7]]
    keys, _ = list_keys(f"{FUNDING_M}{symbol}/", net)
    part["months_f"] = [m for m in sorted(map(when_of, keys)) if not end or m <= end[:7]]
    keys, _ = list_keys(f"{KLINES_D}{symbol}/1d/", net, until=end)
    part["days_k"] = [d for d in sorted(map(when_of, keys)) if not end or d <= end]
    part["listed"] = today


def key_of(kind, symbol, when):
    if kind == "f":
        return f"{FUNDING_M}{symbol}/{symbol}-fundingRate-{when}.zip"
    return f"{KLINES_M if kind == 'm' else KLINES_D}{symbol}/1d/{symbol}-1d-{when}.zip"


def fetch_files(part, wanted, net, today):
    """Fetch, verify and keep archive files: wanted is [(kind, when)]. True when each is in or known bad.

    A file whose request failed is asked again on another run.
    """
    symbol = part["symbol"]
    lacking = lambda: [w for w in wanted if f"{w[0]}:{w[1]}" not in part["files"]  # noqa: E731
                       and f"{w[0]}:{w[1]}" not in part["bad"]]
    todo = lacking()

    def one(item):
        kind, when = item
        text, digest = read_zip(key_of(kind, symbol, when), net)
        return (parse_funding if kind == "f" else parse_klines)(text, when, "d" if kind == "d" else "m"), digest

    for at in range(0, len(todo), CHUNK):
        net.check_time()
        chunk = todo[at:at + CHUNK]
        with concurrent.futures.ThreadPoolExecutor(max_workers=WORKERS) as pool:
            futures = [(item, pool.submit(one, item)) for item in chunk]
        stopped, broke = None, None  # the pool has finished: keep every file that came before acting on a failure
        for (kind, when), future in futures:
            name = f"{kind}:{when}"
            exc = future.exception()
            if exc is None:
                rows, digest = future.result()
                keep_rows(part, "funding" if kind == "f" else "klines", rows)
                part["files"][name] = digest
                part["failed"].pop(name, None)
                net.files += 1
            elif isinstance(exc, BudgetStop):
                stopped = str(exc)
                continue
            elif not isinstance(exc, Exception):
                raise exc  # the process is being stopped
            elif isinstance(exc, (BadFile, zipfile.BadZipFile, UnicodeDecodeError)):
                part["bad"][name] = str(exc)[:160]
                exc = None  # the request worked; the content is the name's problem
            else:
                # only a failure that is about this file counts against the name; an outage does not
                own = isinstance(exc, Mismatch) or (isinstance(exc, urllib.error.HTTPError) and exc.code == 404)
                days = sorted(set(part["failed"].get(name, [])) | ({today} if own else set()))
                part["failed"][name] = days
                if len(days) >= FAIL_DAYS:
                    part["bad"][name] = f"failed on {len(days)} days, last: {type(exc).__name__}: {exc}"[:160]
            try:
                net.outcome(exc is not None, f"{symbol} {name}: {exc}")
            except Stop as stop:
                broke = broke or stop
        if stopped or broke:
            raise broke or Stop(stopped)
    return not lacking()


def keep_rows(part, what, rows):
    """Put fetched days into the part. Archive rows replace API rows; a day whose value then differs is remembered."""
    have = part[what]
    for day, row in rows.items():
        old = have.get(day)
        if old is not None and old[-1] != "a" and row[-1] != "m":
            continue  # a monthly or daily archive row stands unless a monthly one comes
        if old is not None and abs(old[0] - row[0]) > CLOSE_TOL * max(abs(old[0]), 1e-12) and (
                what == "klines" or abs(old[0] - row[0]) > FUNDING_TOL):
            part["restated"] = (part["restated"] + [f"{what} {day}: {old[0]} -> {row[0]}"])[-50:]
        have[day] = row


def ranges(runs, size):
    out = []
    for first, last in runs:
        while first <= last:
            stop = min(last, pl.shift(first, size - 1))
            out.append((first, stop))
            first = pl.shift(stop, 1)
    return out


def fetch_prints(symbol, first, last, getter):
    """Every settlement [(epoch ms, rate)] of the days first..last, page after page, oldest first.

    Both days are over, so the run ends with the last settlement there is and no sum is of a part day. A blank rate is
    left out, as everywhere. An answer that is not a list of settlements raises ValueError and the run is asked again.
    """
    lo, hi, out = ap._ms(first), ap._ms(last) + ap.DAY_MS - 1, []
    while lo <= hi:
        rows = json.loads(getter(f"{FUNDING_URL}?symbol={quote(symbol, safe='')}&startTime={lo}&endTime={hi}&limit=1000",
                                 timeout=30))
        if not isinstance(rows, list):
            raise ValueError("the answer is not a list of settlements")
        page = [(int(row["fundingTime"]), row.get("fundingRate")) for row in rows]
        out += [(stamp, float(rate)) for stamp, rate in page if rate not in (None, "") and lo <= stamp <= hi]
        if len(page) < FUNDING_PAGE:
            break
        newest = max(stamp for stamp, _rate in page)
        if newest < lo:
            raise ValueError("a page of settlements from before the days asked for")
        lo = newest + 1
    return out


def ask_api(part, what, runs, net):
    """Ask the API for runs of days no archive file has. A run asked once is not asked again: the answer is final."""
    symbol = part["symbol"]
    for first, last in ranges(runs, API_DAYS if what == "klines" else FUNDING_DAYS):
        memo = f"{what} {first}..{last}"
        if memo in part["asked"]:
            continue
        net.check_time()
        try:
            if what == "klines":
                rows = {r["date"]: [r["close"], r["high"], r["low"], r["volume_base"], r["volume_usd"], "a"]
                        for r in ap.fetch_bars(symbol, first, last, net.api)}
            else:
                prints = fetch_prints(symbol, first, last, net.api)
                rows = {day: [got["funding_rate"], got["funding_count"], got["funding_interval_hours"], "a"]
                        for day, got in sum_funding(sorted(prints), _hours(prints, 8)).items()}
        except BudgetStop as exc:
            raise Stop(str(exc)) from None
        except urllib.error.HTTPError as exc:
            if exc.code in (403, 418, 451):  # the exchange shut this address out: not one request more
                raise Stop(f"Binance answered {exc.code} to {symbol} {what}") from None
            if exc.code != 400:
                net.outcome(True, f"{symbol} {memo}: {exc}")
                return False
            rows = {}  # 400 is 'invalid symbol': the API has nothing for this name
        except Exception as exc:  # noqa: BLE001 - asked again on the next run
            net.outcome(True, f"{symbol} {memo}: {type(exc).__name__}: {exc}")
            return False
        net.outcome(False)
        keep_rows(part, what, rows)
        part["asked"].append(memo)
    return True


def advance(part, seen, target, net, today):
    """Fetch what one contract still lacks for this target. True when nothing is left to fetch; raises Stop when out of
    time. Order: the monthly files, the days they lack, the API's days, then funding for the months that traded."""
    symbol = part["symbol"]
    if needs_listing(part, seen, target, today):
        net.check_time()
        try:
            list_contract(symbol, part, seen, net, today)
        except BudgetStop as exc:
            raise Stop(str(exc)) from None
        except (Refused, *TROUBLE) as exc:
            net.outcome(True, f"{symbol} listing: {exc}")
            return False
    end = min(end_of(seen) or target, target)
    if not fetch_files(part, [("m", m) for m in part["months_k"]], net, today):
        return False  # its days would all be asked for one by one
    # days after the last monthly file are cheaper from the API, one call for all of them, where it still serves the
    # name; of a symbol that was settled and listed again it has the new contract's days only
    last_month = month_end(part["months_k"][-1]) if part["months_k"] else ""
    lacking = [d for d in part["days_k"] if d not in part["klines"] and d <= end
               and (d <= last_month or not served(seen) or d < seen["onboard_date"])]
    ok = fetch_files(part, [("d", d) for d in lacking], net, today)
    if served(seen) and ok:
        first = min(part["klines"], default=seen["onboard_date"])
        first = min(first, seen["onboard_date"]) if seen["onboard_date"] else first
        ok = ask_api(part, "klines", pl.missing_runs(part["klines"], first, end), net)
    traded = [d for d, row in part["klines"].items() if row[3] > 0 and d <= end]
    months = {d[:7] for d in traded}
    ok = fetch_files(part, [("f", m) for m in part["months_f"] if m in months], net, today) and ok
    if served(seen) and ok:
        # only days the contract traded: a run of them without a settlement in any archive file
        runs, unfunded = [], sorted(d for d in traded if d not in part["funding"])
        for day in unfunded:
            if runs and pl.shift(runs[-1][1], 1) == day:
                runs[-1][1] = day
            else:
                runs.append([day, day])
        ok = ask_api(part, "funding", runs, net)
    return ok


# ---------------------------------------------------------------- from fetched days to files
def panel_days(symbol):
    """{day: (close, funding or None)} from data/panel_xs, read only. Empty when it has no file for the name."""
    try:
        frame = pd.read_csv(ap.path_for(symbol), usecols=lambda c: c in ("date", "close", "funding_rate"))
    except (OSError, ValueError):
        return {}
    if "date" not in frame.columns or "close" not in frame.columns:
        return {}
    funding = frame["funding_rate"] if "funding_rate" in frame.columns else pd.Series(float("nan"), index=frame.index)
    return {str(d)[:10]: (float(c), None if pd.isna(f) else float(f))
            for d, c, f in zip(frame["date"], frame["close"], funding) if pd.notna(c)}


def compare(rows, panel):
    """The overlap with data/panel_xs on traded days: days, days apart, the worst gap, and the same for funding."""
    out = {"overlap_days": 0, "overlap_differ": 0, "overlap_worst": 0.0, "funding_overlap": 0, "funding_differ": 0,
           "first_differ": ""}
    for row in rows:
        had = panel.get(row["date"])
        if had is None or not row["volume_base"] > 0:
            continue
        away = abs(had[0] / row["close"] - 1)
        out["overlap_days"] += 1
        out["overlap_worst"] = max(out["overlap_worst"], away)
        if not away <= CLOSE_TOL:
            out["overlap_differ"] += 1
            out["first_differ"] = out["first_differ"] or f"{row['date']} here {row['close']:g} panel {had[0]:g}"
        if had[1] is not None and row["funding_rate"] != "":
            out["funding_overlap"] += 1
            gap = abs(had[1] - row["funding_rate"])
            out["funding_differ"] += not (gap <= FUNDING_TOL or gap <= 1e-3 * abs(row["funding_rate"]))
    return out


def assemble(part, seen, target):
    """The contract's rows in date order, up to its settlement or the target."""
    end = min(end_of(seen) or target, target)
    rows = []
    for day in sorted(d for d in part["klines"] if d <= end):
        close, high, low, base, usd, source = part["klines"][day]
        rate, count, hours, _src = part["funding"].get(day, ["", "", "", ""])
        rows.append({"date": day, "close": close, "high": high, "low": low, "volume_base": base, "volume_usd": usd,
                     "funding_rate": rate, "funding_count": count, "funding_interval_hours": hours, "partial": 0,
                     "source": source})
    return rows


def build(part, seen, target, now):
    """Write one symbol's files and return its index rows. A refused name's files go to refused/."""
    symbol = part["symbol"]
    alive = seen.get("status") == "TRADING"
    coin, multiplier = pl.split_symbol(symbol)
    common = {"symbol": symbol, "base": coin, "multiplier": multiplier, "built_at": now.strftime("%Y-%m-%dT%H:%M:%SZ")}

    def label(contract, last):
        """What the exchange says of the contract that ended on last; nothing when it no longer lists that one."""
        return {"kind": contract.get("contract_type") or "unknown", "status": contract.get("status") or "not_listed",
                "crypto": int(pl.is_coin(symbol, seen, contract, last, is_crypto)),
                "onboard_date": contract.get("onboard_date", ""), "settle_date": contract.get("settle_date", "")}

    rows = assemble(part, seen, target)
    contracts = pl.lives(rows)
    own = [pl.contract_of(seen, life["rows"][0]["date"], life["rows"][-1]["date"]) for life in contracts]
    # a contract listed under an old symbol that has no traded day yet: what is here is the old one's, and it is dead
    unborn = bool(contracts) and own[-1] is not seen
    if alive and contracts and not unborn:
        contracts = pl.lives(rows, alive=True)  # with the days it did not trade up to now
    if part["bad"]:
        name, why = next(iter(part["bad"].items()))
        reason = f"{len(part['bad'])} archive files failed, first {name}: {why}"
    else:
        reason = ""
    if not contracts:
        why = reason or ("never traded: no bar with volume" if rows or part["months_k"] or part["days_k"]
                         else "no file in the archive and no bar from the API")
        return [{**common, **label(seen, target), "id": symbol, "state": "refused" if reason else "empty", "reason": why,
                 "alive": int(alive), "rows": 0}]
    panel, checks = panel_days(symbol), []
    for life in contracts:
        checks.append(compare(life["rows"], panel))
    days = sum(c["overlap_days"] for c in checks)
    differ = sum(c["overlap_differ"] for c in checks)
    if not reason and differ > max(1, CLOSE_SHARE * days):
        first = next(c["first_differ"] for c in checks if c["first_differ"])
        reason = f"{differ} of {days} closes differ from data/panel_xs by more than {CLOSE_TOL:.2%}, first {first}"
    out = []
    for number, (life, check) in enumerate(zip(contracts, checks), 1):
        last = number == len(contracts)
        body = life["rows"]
        living = alive and last and not unborn
        said = label(own[number - 1], body[-1]["date"])
        if number > 1 and own[number - 2] is own[number - 1]:
            said["onboard_date"] = ""  # its contract was listed in the life before and went on after a stop
        if not last and own[number] is own[number - 1]:
            said["settle_date"] = ""
        body[0]["partial"] = 1
        if not living:
            body[-1]["partial"] = 1
        contract = pl.life_id(symbol, number)
        holes = pl.missing_runs([r["date"] for r in body])
        folder = "refused" if reason else ""
        text = io.StringIO()
        writer = csv.DictWriter(text, fieldnames=pl.COLUMNS, lineterminator="\n")
        writer.writeheader()
        writer.writerows(body)
        name = pl.file_name(contract)
        os.makedirs(store(folder), exist_ok=True)
        data_guard.write_atomic(store(folder, name), lambda handle, text=text: handle.write(text.getvalue()))
        if reason and os.path.exists(store(name)):  # an earlier build of a name that fails now leaves the store
            os.replace(store(name), store("refused", name + ".prev"))
        traded = [r for r in body if r["volume_base"] > 0]
        out.append({
            **common, **said, "id": contract, "file": f"refused/{name}" if reason else name,
            "state": "refused" if reason else "ok", "reason": reason, "life": number, "lives": len(contracts), "starts_by": life["starts_by"],
            "gap_absent": life["absent"], "alive": int(living), "first_day": body[0]["date"], "last_day": body[-1]["date"],
            "rows": len(body), "holes": " ".join(f"{a}..{b}" for a, b in holes),
            "hole_days": sum(pl.days_between(a, b) + 1 for a, b in holes), "flat_days": len(body) - len(traded),
            "funded_days": sum(r["funding_rate"] != "" for r in body),
            "funding_missing": sum(r["funding_rate"] == "" for r in traded if not r["partial"]),
            "restated": len(part["restated"]),  # days whose API value the archive later gave differently, whole symbol
            **{f"source_{s}": sum(r["source"] == s for r in body) for s in "mda"},
            "overlap_days": check["overlap_days"], "overlap_differ": check["overlap_differ"],
            "overlap_worst": f"{check['overlap_worst']:.2e}", "funding_overlap": check["funding_overlap"],
            "funding_differ": check["funding_differ"],
            "sha256": hashlib.sha256(text.getvalue().encode("utf-8")).hexdigest()})
    if unborn and not reason and seen.get("status") != "not_listed":
        number = len(contracts) + 1
        out.append({**common, **label(seen, target), "id": pl.life_id(symbol, number), "state": "empty", "life": number,
                    "reason": "a new contract under the symbol, no day with volume yet", "alive": int(alive), "rows": 0})
    return out


def save_index(index):
    def write(handle):
        writer = csv.DictWriter(handle, fieldnames=pl.INDEX_FIELDS, lineterminator="\n", restval="")
        writer.writeheader()
        for symbol in sorted(index):
            writer.writerows(index[symbol])
    data_guard.write_atomic(store("index.csv"), write)


def load_index():
    out = {}
    for row in pl.read_index():
        out.setdefault(row["symbol"], []).append(row)
    return out


# ---------------------------------------------------------------- the round
def run(getter=None, now=None, max_seconds=None, symbols=None, redo=None, clock=None):
    """Work on the round until it is done or the time is up. Returns the run's summary."""
    now = now or datetime.now(timezone.utc)
    today = now.strftime("%Y-%m-%d")
    yesterday = pl.shift(today, -1)
    os.makedirs(store("parts"), exist_ok=True)
    meta = load_json(store("meta.json"), {})
    census = load_json(store("census.json"), {})
    out = {"date": today, "target": meta.get("target"), "refused": {}, "waiting": [], "built": 0, "stopped": None,
           "idle": False, "completed": False}
    for symbol in redo or ():
        meta.get("done", {}).pop(symbol, None)
        if os.path.exists(store("parts", f"{symbol}.json")):
            os.remove(store("parts", f"{symbol}.json"))
    known = len(census.get("symbols", {}))  # none: no round yet, or its census is gone and the round starts over
    complete = bool(meta.get("target") and known) and not pending(census, meta)
    if complete and meta.get("complete_to") != meta["target"]:  # the run that built the last name was killed before this
        finish(meta, now)
        out.update(completed=True, left=0, symbols=known, files=0, archive_calls=0, api_calls=0)
        return out
    due = not meta.get("target") or not known or (complete and pl.shift(meta["target"], ROUND_DAYS) <= yesterday)
    if complete and not due:
        out.update(idle=True, left=0, symbols=known,
                   refused_before=sorted({r["symbol"] for r in pl.read_index() if r["state"] == "refused"}))
        return out
    if shutil.disk_usage(pl.STORE).free < MIN_FREE:
        raise Refused(f"under {MIN_FREE / 1e9:.0f} GB free on the disk: nothing fetched")
    net = Net(getter, max_seconds, clock)
    index = load_index()
    try:
        if due:
            try:
                census = take_census(net, census, now)
            except (Refused, BudgetStop, *TROUBLE) as exc:
                # the last census still describes the store; the round waits for a full listing
                raise Refused(f"no new listing: {exc}"[:240]) from None
            save_json(store("census.json"), census)
            meta = {"target": yesterday, "round_started": now.strftime("%Y-%m-%dT%H:%M:%SZ"), "done": {},
                    "complete_to": meta.get("complete_to")}
            save_json(store("meta.json"), meta)
        out["target"] = target = meta["target"]
        for symbol in pending(census, meta):
            if symbols and symbol not in symbols:
                continue
            seen = census["symbols"][symbol]
            path = store("parts", f"{symbol}.json")
            part = {**new_part(symbol), **load_json(path, {})}
            before = json.dumps(part, sort_keys=True)
            try:
                ready = advance(part, seen, target, net, today)
            finally:
                if json.dumps(part, sort_keys=True) != before:
                    save_json(path, part)
            if not ready:
                out["waiting"].append(symbol)  # one of its requests failed; asked again on the next run
                continue
            rows = build(part, seen, target, now)
            for old in index.get(symbol, ()):
                if old.get("state") == "ok" and old["id"] not in {r["id"] for r in rows if r["state"] == "ok"} \
                        and os.path.exists(store(old["file"])):
                    os.makedirs(store("refused"), exist_ok=True)
                    os.replace(store(old["file"]), store("refused", old["file"]))  # a life this build no longer has
            index[symbol] = rows
            meta["done"][symbol] = target
            out["built"] += 1
            if rows[0]["state"] == "refused":
                out["refused"][symbol] = rows[0]["reason"]
            if out["built"] % SAVE_EVERY == 0:
                save_index(index)
                save_json(store("meta.json"), meta)
    except Stop as exc:
        out["stopped"] = str(exc)
    finally:
        if out["built"]:
            save_index(index)
            save_json(store("meta.json"), meta)
        out.update(archive_calls=net.archive_calls, api_calls=net.api_calls, files=net.files)
    out["left"] = len(pending(census, meta))
    out["symbols"] = len(census["symbols"])
    if not out["left"]:
        finish(meta, now)
        out["completed"] = True
    return out


def finish(meta, now):
    """Every contract is built: say up to which day the store is whole."""
    meta.update(complete_to=meta["target"], completed_at=now.strftime("%Y-%m-%dT%H:%M:%SZ"))
    save_json(store("meta.json"), meta)


def pending(census, meta):
    """The contracts this round still has to bring to its target, the two benchmarks first."""
    done = meta.get("done", {})
    left = [s for s in census.get("symbols", {}) if s not in done]
    return sorted(left, key=lambda s: (s not in ("BTCUSDT", "ETHUSDT"), s))


# ---------------------------------------------------------------- what the store holds
def coverage(rows=None):
    """Names per year alive and dead, holes, agreement with data/panel_xs and the refused names, from the index."""
    rows = pl.read_index() if rows is None else rows
    good = [r for r in rows if r["state"] == "ok"]
    years = {}
    for year in range(2019, int(max((r["last_day"] for r in good), default="2019")[:4]) + 1):
        y = str(year)
        traded = [r for r in good if r["first_day"][:4] <= y <= r["last_day"][:4]]
        if traded:
            years[y] = {"traded": len(traded), "alive_now": sum(r["alive"] == "1" for r in traded),
                        "dead_now": sum(r["alive"] != "1" for r in traded),
                        "listed": sum(r["first_day"][:4] == y for r in good),
                        "ended": sum(r["alive"] != "1" and r["last_day"][:4] == y for r in good),
                        "coins": sum(r["crypto"] == "1" for r in traded)}
    number = lambda row, key: float(row.get(key) or 0)  # noqa: E731
    total = lambda key: int(sum(number(r, key) for r in good))  # noqa: E731
    return {
        "contracts": len(good), "symbols": len({r["symbol"] for r in good}), "alive": sum(r["alive"] == "1" for r in good),
        "dead": sum(r["alive"] != "1" for r in good), "days": total("rows"), "years": years,
        "relisted": sorted({r["symbol"] for r in good if number(r, "lives") > 1}),
        "holes": {r["id"]: r["holes"] for r in good if r["holes"]}, "hole_days": total("hole_days"),
        "flat_days": total("flat_days"), "funded_days": total("funded_days"), "funding_missing": total("funding_missing"),
        "sources": {s: total(f"source_{s}") for s in "mda"},
        "restated": {r["symbol"]: int(number(r, "restated")) for r in good if number(r, "restated")},
        "overlap": {"names": sum(number(r, "overlap_days") > 0 for r in good), "days": total("overlap_days"),
                    "days_apart": total("overlap_differ"), "tolerance": CLOSE_TOL,
                    "worst": max((number(r, "overlap_worst") for r in good), default=0.0),
                    "names_without": sorted(r["id"] for r in good if not number(r, "overlap_days"))},
        "funding_overlap": {"days": total("funding_overlap"), "days_apart": total("funding_differ"),
                            "names_over_5_percent": sorted(r["id"] for r in good if number(r, "funding_overlap") >= 20
                                                           and number(r, "funding_differ") > 0.05 * number(r, "funding_overlap"))},
        "renames": renames(good),
        "refused": {r["symbol"]: r["reason"] for r in rows if r["state"] == "refused"},
        "empty": {r["symbol"]: r["reason"] for r in rows if r["state"] == "empty"},
    }


def renames(good):
    """The known renames with the ratio the store's own closes show; confirmed false means do not link the two."""
    by_symbol, out = {}, []
    for row in good:
        by_symbol.setdefault(row["symbol"], []).append(row)

    def closes(row):
        frame = pl.read_life(row)
        frame = frame[frame["volume_base"] > 0]
        return list(zip(frame["date"], frame["close"]))

    for old, new, ratio in pl.RENAMES:
        if old not in by_symbol or new not in by_symbol:
            continue
        sure, measured = pl.link_of(closes(by_symbol[old][-1]), closes(by_symbol[new][-1]), ratio)
        out.append({"old": old, "new": new, "stated": ratio, "measured": measured, "confirmed": bool(sure)})
    return out


def record(out, writer=None):
    if writer is None:
        from regime_tester.results_io import write_result as writer
    payload = {**{k: out.get(k) for k in ("date", "target", "symbols", "refused", "archive_calls", "api_calls")},
               "coverage": coverage()}
    return writer("long_store", payload, inputs=["data/panel_xs_long/index.csv", "data/panel_xs_long/census.json"])


def stand(day, listing=""):
    """What stands refused after a run, {name: {"why", "since"}}, also written to REFUSED_STATE: every name the index has
    as refused, and 'round' when this run could not get a listing. A name goes once a build of it passed."""
    earlier = load_json(REFUSED_STATE, {})
    why = {row["symbol"]: row["reason"] for row in pl.read_index() if row["state"] == "refused"}
    why.update({"round": listing} if listing else {})
    standing = {name: {"why": reason, "since": (earlier.get(name) or {}).get("since") or day}
                for name, reason in why.items()}
    if standing != earlier:
        try:
            save_json(REFUSED_STATE, standing)
        except OSError as exc:  # the exit says that something stands; the next run writes the names
            print(f"UNSTAMPED panel_xs_long: ops/{os.path.basename(REFUSED_STATE)}: {type(exc).__name__}"[:200])
    return standing


def standing_lines(standing, told=()):
    """One line for what stands refused from earlier runs, or none."""
    names = sorted(set(standing) - set(told))
    if not names:
        return []
    return [f"REFUSED panel_xs_long: {len(names)} still refused since {min(standing[n]['since'] for n in names)}: "
            f"{' '.join(names[:SHOW])}" + (f" and {len(names) - SHOW} more" if len(names) > SHOW else "")
            + f" (ops/{os.path.basename(REFUSED_STATE)})"]


def report_lines(got):
    text = ["year  traded  alive_now  dead_now  listed  ended  coins"]
    text += [f"{y}  {r['traded']:6d}  {r['alive_now']:9d}  {r['dead_now']:8d}  {r['listed']:6d}  {r['ended']:5d}  "
             f"{r['coins']:5d}" for y, r in got["years"].items()]
    text.append(f"contracts {got['contracts']} ({got['alive']} alive, {got['dead']} dead) of {got['symbols']} symbols, "
                f"{got['days']} days; relisted: {' '.join(got['relisted']) or 'none'}")
    text.append(f"holes: {got['hole_days']} days in {len(got['holes'])} contracts; flat days {got['flat_days']}; traded days "
                f"without funding {got['funding_missing']}")
    over = got["overlap"]
    text.append(f"data/panel_xs overlap: {over['days']} days of {over['names']} contracts, {over['days_apart']} apart by more "
                f"than {over['tolerance']:.2%}, worst {over['worst']:.2%}; funding {got['funding_overlap']['days']} days, "
                f"{got['funding_overlap']['days_apart']} apart")
    text += [f"refused {symbol}: {why}" for symbol, why in got["refused"].items()]
    return text


def lines(out):
    text = [f"REFUSED panel_xs_long {symbol}: {why}" for symbol, why in list(out["refused"].items())[:SHOW]]
    if len(out["refused"]) > SHOW:
        text.append(f"REFUSED panel_xs_long: and {len(out['refused']) - SHOW} more (state refused in index.csv)")
    if out["idle"]:
        bad = out["refused_before"]
        text.append(f"SUMMARY panel_xs_long {out['date']}: complete to {out['target']}, {out['symbols']} symbols, nothing due"
                    + (f"; {len(bad)} refused and not in the store: {' '.join(bad[:SHOW])}" if bad else ""))
        return text
    if out["waiting"]:
        text.append(f"WAITING panel_xs_long: a request failed for {' '.join(out['waiting'][:SHOW])}"
                    + (f" and {len(out['waiting']) - SHOW} more" if len(out["waiting"]) > SHOW else "")
                    + "; asked again on the next run")
    text.append(f"SUMMARY panel_xs_long {out['date']}: to {out['target']}: {out['built']} symbols built, {out['left']} of "
                f"{out['symbols']} left, {len(out['refused'])} refused, {out['files']} archive files, "
                f"{out['archive_calls']} archive and {out['api_calls']} API requests"
                + ("; round complete" if out["completed"] else "")
                + (f"; stopped: {out['stopped'][:80]}" if out["stopped"] else ""))
    return text


def main(argv=None, getter=None, now=None, writer=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--max-seconds", type=float, help="start nothing new after this many seconds")
    parser.add_argument("--symbols", help="only these, comma separated")
    parser.add_argument("--redo", help="fetch these again from nothing, comma separated")
    parser.add_argument("--report", action="store_true", help="print the coverage; no network, no write")
    args = parser.parse_args(argv)
    if args.report:
        print("\n".join(report_lines(coverage())))
        return 0
    split = lambda text: [s.strip() for s in text.split(",") if s.strip()] if text else None  # noqa: E731
    os.makedirs(os.path.dirname(LOCK), exist_ok=True)
    with open(LOCK, "a+") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            print("WAITING panel_xs_long: another run holds ops/locks/panel_xs_long.lock")
            return 3 if load_json(REFUSED_STATE, {}) else 75
        day = (now or datetime.now(timezone.utc)).strftime("%Y-%m-%d")
        try:
            out = run(getter=getter, now=now, max_seconds=args.max_seconds, symbols=split(args.symbols),
                      redo=split(args.redo))
        except Refused as exc:
            for line in standing_lines(stand(day, str(exc)), told=("round",)):
                print(line)
            print(f"REFUSED panel_xs_long {day}: {exc}; nothing changed")
            return 3
        standing = stand(day)
        code = 3 if standing else 0 if out["idle"] or out["completed"] else 75
        if out["completed"]:
            try:
                record(out, writer)
            except Exception as exc:  # noqa: BLE001 - the store is written; only the record is missing
                print(f"UNSTAMPED panel_xs_long: {type(exc).__name__}: {exc}"[:200])
                code = code or 1
    for line in ([] if out["idle"] else standing_lines(standing, out["refused"])) + lines(out):
        print(line)
    return code


if __name__ == "__main__":
    sys.exit(main())
