"""Shared call budget for every market-data pull.

Per-minute token buckets held in a file lock, so every script on this machine
draws from the same budget: 22 calls for the shared pulls, 8 for the live
daemon, 8 for the intraday backfill, 200 for Laevitas, and two for the long
daily store so it never takes a shared call: 240 for Binance's file archive
and 40 for its API. A 429 is pacing, not failure: honour Retry-After exactly once, then stop. The caller keeps what it
has already written and resumes on the next run. No call is ever retried twice
inside one run.

Coinalyze has its own bucket, weighted by cost. The vendor allows 40 calls a
minute per key and counts each symbol in a request as one call, so a request
for 10 symbols costs 10. At most 36 symbol-calls go out in any 60 seconds,
whoever sends them, and a vendor 429 holds every Coinalyze caller on the box
until its Retry-After has passed (refresh_coinalyze extends the hold while it
backs off). Both live under new keys in the state file,
never under an old one: daemons still running an older copy of this module
read the old keys as lists of plain timestamps, and rewrite the file with the
keys they do not know left as they are.
"""

import contextlib
import email.utils
import fcntl
import json
import math
import os
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import timezone

BUDGET_PER_MINUTE = 22
RESERVED_PER_MINUTE = 8
LAEVITAS_PER_MINUTE = 200
ARCHIVE_PER_MINUTE = 240  # files from data.binance.vision, which is object storage, not the exchange's API
LONG_STORE_PER_MINUTE = 40  # panel_xs_long's fapi calls: at most weight 400 of the 2,400 a minute Binance allows
COINALYZE_PER_MINUTE = 36  # symbol-calls; the vendor's 40 less headroom for a probe
COINALYZE_HOST = "api.coinalyze.net"
COINALYZE_KEY = "coinalyze_w"  # [[t, cost], ...] for the last 60 seconds
COOLDOWN = "cooldown"  # {"coinalyze": epoch seconds}: no Coinalyze call before it
STATE = "/opt/data/workspace/regime-tester/data/rate_bucket.json"
LOCK = STATE + ".lock"


def _take(now, allowance):
    os.makedirs(os.path.dirname(STATE), exist_ok=True)
    with open(LOCK, "a+") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        try:
            state = json.load(open(STATE)) if os.path.exists(STATE) else {}
        except json.JSONDecodeError:
            state = {}
        stamps = state.setdefault(allowance, [])
        cap = {"live": RESERVED_PER_MINUTE, "laevitas": LAEVITAS_PER_MINUTE,
               "intraday": RESERVED_PER_MINUTE, "archive": ARCHIVE_PER_MINUTE,
               "long_store": LONG_STORE_PER_MINUTE}.get(
            allowance, BUDGET_PER_MINUTE)
        window = [t for t in stamps if now - t < 60]
        wait = 0.0
        if len(window) >= cap:
            wait = 60 - (now - window[0]) + 0.1
        else:
            window.append(now)
            state[allowance] = window
            json.dump(state, open(STATE + ".tmp", "w"))
            os.replace(STATE + ".tmp", STATE)
        fcntl.flock(lock, fcntl.LOCK_UN)
    return wait


def acquire(allowance="shared", wait=True):
    """Block until the named allowance has a token.

    The live daemon draws from its own reserved allowance. Every other pull
    draws from the shared one. The two never compete, so a busy research pull
    cannot starve the live board and the board cannot trip a research pull.
    A caller that passes wait=False gets the seconds to wait, or 0 when a
    token is free, so a job that shares the scheduler can stop and let the
    next slot retry instead of holding the loop.
    """
    while True:
        delay = _take(time.time(), allowance)
        if delay <= 0:
            return 0.0
        if not wait:
            return delay
        time.sleep(delay)


# ---------------------------------------------------------------- Coinalyze, weighted by symbols
@contextlib.contextmanager
def _locked():
    os.makedirs(os.path.dirname(STATE), exist_ok=True)
    with open(LOCK, "a+") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(lock, fcntl.LOCK_UN)


def _read_state():
    try:
        with open(STATE) as f:
            state = json.load(f)
    except (OSError, ValueError):
        return {}
    return state if isinstance(state, dict) else {}


def _write_state(state):
    """tmp, flushed and synced, then renamed: the 2026-11-29 full disk truncated files written without fsync."""
    tmp = STATE + ".tmp"
    with open(tmp, "w") as f:
        json.dump(state, f)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, STATE)


def _window(state, now):
    window = []
    for entry in state.get(COINALYZE_KEY) or []:
        try:
            t, cost = float(entry[0]), int(entry[1])
        except (TypeError, ValueError, IndexError):
            continue
        if now - t < 60:
            window.append([t, cost])
    return sorted(window)


def _cooldown(state):
    held = state.get(COOLDOWN)
    try:
        return float(held.get("coinalyze") or 0) if isinstance(held, dict) else 0.0
    except (TypeError, ValueError):
        return 0.0


def take_coinalyze(cost, now=None):
    """Book a Coinalyze request of `cost` symbols. Returns 0 once booked, else the seconds to wait.

    A request that costs more than the whole minute can never be booked, so it
    raises ValueError and the caller sends fewer symbols per request.
    """
    cost = max(int(cost), 1)
    if cost > COINALYZE_PER_MINUTE:
        raise ValueError(f"a request for {cost} symbols costs more than the {COINALYZE_PER_MINUTE} "
                         f"symbol-calls a minute allows; send fewer symbols per request")
    now = time.time() if now is None else now
    with _locked():
        state = _read_state()
        until = _cooldown(state)
        if now < until:
            return until - now
        window = _window(state, now)
        over = sum(c for _, c in window) + cost - COINALYZE_PER_MINUTE
        if over > 0:
            # wait until enough of the window has aged out to fit this cost
            for t, c in window:
                over -= c
                if over <= 0:
                    return 60 - (now - t) + 0.1
        window.append([now, cost])
        state[COINALYZE_KEY] = window
        _write_state(state)
    return 0.0


def wait_coinalyze(cost, deadline=None, clock=None, sleep=None):
    """Block until a request of `cost` symbols is booked. False when it could not go before `deadline` (epoch)."""
    clock, sleep = clock or time.time, sleep or time.sleep
    while True:
        delay = take_coinalyze(cost, now=clock())
        if delay <= 0:
            return True
        if deadline is not None and clock() + delay > deadline:
            return False
        sleep(delay)


def coinalyze_cooldown(seconds, now=None):
    """Hold every Coinalyze caller on the box for `seconds`. Never shortens a cooldown already set; returns its end."""
    now = time.time() if now is None else now
    with _locked():
        state = _read_state()
        until = max(_cooldown(state), now + seconds)
        held = state.get(COOLDOWN)
        state[COOLDOWN] = dict(held if isinstance(held, dict) else {}, coinalyze=until)
        _write_state(state)
    return until


def coinalyze_usage(now=None):
    """(symbol-calls booked in the last 60 s, cooldown end or None): what a 429 line and a status report show."""
    now = time.time() if now is None else now
    with _locked():
        state = _read_state()
    until = _cooldown(state)
    return sum(c for _, c in _window(state, now)), (until if until > now else None)


def coinalyze_cost(url):
    """Symbol-calls a Coinalyze URL costs: one per symbol, one when it names none. None for any other host."""
    parts = urllib.parse.urlparse(url)
    if parts.hostname != COINALYZE_HOST:
        return None
    symbols = urllib.parse.parse_qs(parts.query).get("symbols", [""])[0]
    return max(len([s for s in symbols.split(",") if s]), 1)


def retry_after(value, default=60.0, now=None):
    """Seconds a Retry-After header asks for, given as seconds or as an HTTP date; float() alone raised on a date.

    A missing or unreadable header gives the default.
    """
    if value is None:
        return float(default)
    text = str(value).strip()
    try:
        seconds = float(text.rstrip("sS").strip())
    except ValueError:
        try:
            when = email.utils.parsedate_to_datetime(text)
        except (TypeError, ValueError, IndexError):
            return float(default)
        if when.tzinfo is None:
            when = when.replace(tzinfo=timezone.utc)
        seconds = when.timestamp() - (time.time() if now is None else now)
    if not math.isfinite(seconds):
        return float(default)
    return max(seconds, 0.0)


def get(url, headers=None, timeout=90, allowance="shared", wait=True):
    """One GET. Returns the response body, or raises BudgetStop on a second 429.

    allowance names the bucket: "shared" for every pull but the live daemon,
    "live" for the daemon's reserved allowance. wait=False raises BudgetStop
    at once when the bucket is full, instead of sleeping until a token frees.
    A Coinalyze URL also waits for the Coinalyze bucket and cooldown, and a
    429 from it holds every Coinalyze caller on the box.
    """
    delay = acquire(allowance, wait=wait)
    if delay:
        raise BudgetStop(f"{allowance} allowance full, retry in {delay:.0f}s")
    cost = coinalyze_cost(url)
    if cost is not None:
        if wait:
            wait_coinalyze(cost)
        else:
            delay = take_coinalyze(cost)
            if delay:
                raise BudgetStop(f"coinalyze allowance full, retry in {delay:.0f}s")
    req = urllib.request.Request(url, headers=headers or {"User-Agent": "hermes"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.read()
    except urllib.error.HTTPError as exc:
        if exc.code != 429:
            raise
        header = exc.headers.get("Retry-After") if exc.headers else None
        if cost is not None:
            coinalyze_cooldown(retry_after(header) + 1)
        wait = retry_after(header, default=30) + 1
        print(f"429, honoured Retry-After once ({wait:.0f}s), then stopping", flush=True)
        time.sleep(wait)
        acquire(allowance)
        if cost is not None:
            wait_coinalyze(cost)
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return resp.read()
        except urllib.error.HTTPError as again:
            if again.code == 429:
                if cost is not None:
                    coinalyze_cooldown(retry_after(again.headers.get("Retry-After") if again.headers else None) + 1)
                raise BudgetStop(f"429 twice on {url.split('?')[0]}")
            raise


def get_json(url, headers=None, timeout=90, allowance="shared"):
    return json.loads(get(url, headers, timeout, allowance))


class BudgetStop(RuntimeError):
    """The budget or the vendor said stop. What is on disk stands."""


def coinalyze(path, params, key, allowance="shared"):
    """One Coinalyze GET with the key in a header, never in the URL. get() paces it through the Coinalyze bucket."""
    url = "https://api.coinalyze.net/v1/" + path + "?" + urllib.parse.urlencode(params)
    return get_json(url, headers={"api_key": key, "User-Agent": "hermes"}, timeout=90, allowance=allowance)
