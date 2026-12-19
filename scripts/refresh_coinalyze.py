"""Append missing Coinalyze daily bars. Key stays in the env file, never printed.

Coinalyze allows 40 calls a minute per key and counts each symbol in a request
as one call. The funding and OI files hold about 151 series, so one request for
all of them could never succeed (research/log.md 2026-11-21). Each request now
carries at most 10 symbols that share a start day, and waits for the box-wide
Coinalyze bucket in rate_budget (36 symbol-calls a minute, and a cooldown after
any 429). The HTTP is done here, so the refresh never draws on the 'shared'
bucket the Binance backfills use.

Every series resumes from its own last bar, so a symbol that fell behind is
refilled. A series whose last bar is more than 30 days older than the newest in
its file is dead (delisted or renamed) and is skipped. BTC and ETH go first for
every endpoint: the panel keeps a day only when BTC price and BTC funding are
both present. The endpoint file is rewritten atomically after every request, so
a crash or the deadline keeps every chunk already saved.

--deadline counts from the start of the process, lock wait included, so the run
ends within it plus one request. Exit 0 when every live series of every endpoint
is current through yesterday (UTC) or is excused as unserved, or as rejected two
runs in a row (below);
75 when work is left (a 429 that outlasts the deadline, a request that failed
twice, the deadline, or another copy holding ops/locks/refresh_coinalyze.lock);
anything else is a crash. An endpoint file that cannot be read is left as it is
and reported behind as null, the others are still refreshed, and the run exits
1: no rerun fixes it. The last stdout line is the SUMMARY, and
ops/coinalyze_status.json says the same.

A symbol the vendor stopped serving would otherwise keep the run behind until it
ages into the dead set 30 days later, firing a catch-up every six hours. It
shows in one of two ways:

- Unserved: an alt this run requested came back without a bar for yesterday.
- Rejected: the vendor answers 400, 404 or 422 for the symbol asked for alone
  (Binance TradFi and new perps such as HK0700USDT_PERP.A, 2026-12-18).

Coinalyze answers such a 4xx for the whole request, so one bad symbol would sink
the up to nine good ones in its chunk, and those would then share its start day
in every later run and never catch up. So a chunk of more than one symbol that
fails twice with 400, 404 or 422 is split: each symbol is asked for alone, one
request each, in the chunk's order, through the same rate bucket and the same
deadline, and each that comes back is merged and saved exactly as a chunk is
(the endpoint file rewritten after each request). One symbol alone answered
400, 404 or 422 is not asked again in the run: that is the vendor's answer. A
network error or a 5xx still gets its one retry.

A rejection counts only when two runs in a row get it. A short outage or a
maintenance page can answer 404 to everything for a minute, and every symbol
asked for alone in that minute would look rejected while the vendor still has
its bar. So the status file remembers. An alt rejected for the first time is
listed under endpoints[<endpoint>]["rejected_once"] and is still counted behind:
the run exits 75 and the hourly catch-up asks again. An alt the previous run
listed there or under ["rejected"] is asked for alone from the start, never in a
chunk, so it costs one call a run; if the answer is the same it is listed under
["rejected"] and not counted behind, and if its bars come back they are saved and
it is forgotten. Both lists are sorted lists of {"symbol", "http"}.

An unserved alt, or one rejected two runs in a row, does not hold its endpoint
at behind, but only when other live series of the same file already have
yesterday's bar; when nobody has it, the vendor has not published the day yet,
every gap is still behind, and no rejection is recorded. Unserved alts are
listed under endpoints[<endpoint>]["unserved"] (a list of symbols), and a line
per endpoint says what was excused or recorded. BTC and ETH are never excused
or recorded: the panel cannot advance without them, so a 404 for BTC or ETH
keeps the run behind and exits 75.

A request that fails twice other than by 429 or a rejection (a 5xx, a network
error, a 401) skips that chunk and the run goes on; three such in a row stop it,
since the vendor is then down. A split counts as one such failure when none of
its symbols came back, whether they were rejected or failed otherwise: a vendor
that answers 404 to everything would otherwise have every chunk split and spend
the whole deadline, and the box's Coinalyze bucket, on 404s. A lone request the
vendor rejects (a remembered alt, or one that lags on its own) counts neither
way: it cost one call, and the requests around it say whether the vendor is up.
"""

import argparse
import fcntl
import http.client
import json
import math
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import rate_budget  # noqa: E402

ROOT = Path("/opt/data/workspace/regime-tester")
RAW = ROOT / "data" / "raw"
ENV = Path("/opt/data/.env")
STATUS = ROOT / "ops" / "coinalyze_status.json"
LOCK = ROOT / "ops" / "locks" / "refresh_coinalyze.lock"
LOG_429 = ROOT / "ops" / "logs" / "coinalyze_429.log"
BASE = "https://api.coinalyze.net/v1"
USER_AGENT = "regime-tester refresh_coinalyze"

ENDPOINTS = {
    "coinalyze_ohlcv-history.json": "ohlcv-history",
    "coinalyze_funding-rate-history.json": "funding-rate-history",
    "coinalyze_open-interest-history.json": "open-interest-history",
    "coinalyze_liquidation-history.json": "liquidation-history",
    "coinalyze_long-short-ratio-history.json": "long-short-ratio-history",
}
USD = {
    "open-interest-history": "true",
    "liquidation-history": "true",
}
DAY = 86400
GATE = ("BTC", "ETH")  # tokens in each file's "symbols" map, as regime_tester/panel.py reads them
CHUNK = 10  # symbols per request
DEAD_DAYS = 30
TIMEOUT = 60  # per request
PAUSE = 5  # before the one retry of a request that failed other than by 429
REJECTS = (400, 404, 422)  # the vendor rejects these symbols: a chunk is split, one symbol alone is not asked again
EX_TEMPFAIL = 75


def load_key() -> str:
    for line in ENV.read_text().splitlines():
        if line.startswith("COINALYZE_API_KEY="):
            return line.split("=", 1)[1].strip().strip('"').strip("'")
    raise SystemExit("missing key")


def get(endpoint: str, params: dict, key: str) -> list:
    """One GET, the key in a header and never in the URL. Raises on any HTTP or network error."""
    url = f"{BASE}/{endpoint}?{urllib.parse.urlencode(params)}"
    req = urllib.request.Request(url, headers={"api_key": key, "User-Agent": USER_AGENT})
    with urllib.request.urlopen(req, timeout=TIMEOUT) as resp:
        rows = json.loads(resp.read())
    if not isinstance(rows, list):
        raise ValueError(f"{endpoint} answered with a {type(rows).__name__}, not a list")
    return rows


def write_atomic(path: Path, text: str) -> None:
    """tmp, flushed and synced, then renamed: the 2026-11-29 full disk truncated files written without fsync."""
    tmp = path.with_name(path.name + ".tmp")
    with open(tmp, "w") as f:
        f.write(text)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)


def day(t) -> int:
    t = int(t)
    return t - t % DAY


def iso(t) -> str:
    return time.strftime("%Y-%m-%d", time.gmtime(t))


def last_bar(series: dict):
    times = [bar["t"] for bar in series.get("history") or [] if isinstance(bar.get("t"), (int, float))]
    return max(times) if times else None


def assess(payload: dict, end: int) -> dict:
    """Each series' own last bar, which are live, and where each live symbol that is behind starts."""
    data = payload["data"]
    lasts = [last_bar(s) for s in data]
    newest = max((t for t in lasts if t is not None), default=None)
    # an empty history has no last bar to resume from, so it counts with the dead
    live = {i: t for i, t in enumerate(lasts) if t is not None and newest - t <= DEAD_DAYS * DAY}
    todo = {i: t for i, t in live.items() if day(t) < end}
    starts = {}
    for i, t in todo.items():
        symbol = data[i]["symbol"]
        starts[symbol] = min(starts.get(symbol, day(t) + DAY), day(t) + DAY)
    return {"live": live, "todo": todo, "starts": starts, "series": len(data), "dead": len(data) - len(live),
            "last_day": min(day(t) for t in live.values()) if live else None}


UNREADABLE = (OSError, ValueError, KeyError, TypeError, AttributeError)


def read_payload(path: Path) -> dict:
    payload = json.loads(path.read_text())
    if not isinstance(payload, dict) or not isinstance(payload.get("data"), list) or not all(
            isinstance(s, dict) and isinstance(s.get("symbol"), str) for s in payload["data"]):
        raise ValueError("not a Coinalyze history file")
    return payload


def remembered() -> dict:
    """The alts the previous run's ops/coinalyze_status.json lists as rejected (["rejected"] or ["rejected_once"]),
    as {endpoint: set of symbols}. A missing or unreadable file remembers nothing: every rejection is then new."""
    try:
        endpoints = json.loads(STATUS.read_text()).get("endpoints")
    except (OSError, ValueError, AttributeError):
        return {}
    known = {}
    for endpoint, row in (endpoints.items() if isinstance(endpoints, dict) else ()):
        for key in ("rejected", "rejected_once"):
            entries = row.get(key) if isinstance(row, dict) else None
            for entry in entries if isinstance(entries, list) else ():
                if isinstance(entry, dict) and isinstance(entry.get("symbol"), str):
                    known.setdefault(endpoint, set()).add(entry["symbol"])
    return known


def load(end: int, known: dict) -> list:
    """Each endpoint file on its own: one that cannot be read (the 2026-11-29 full disk truncated files) is reported
    and left as it is, and the others are still refreshed, as the old one-endpoint-at-a-time loop did. `known` is
    remembered(): each file keeps the alts of its endpoint, never BTC or ETH."""
    files = []
    for filename, endpoint in ENDPOINTS.items():
        f = {"endpoint": endpoint, "path": RAW / filename}
        try:
            f["payload"] = read_payload(f["path"])
            f["state"] = assess(f["payload"], end)
            gate = {(f["payload"].get("symbols") or {}).get(token) for token in GATE}
            f["remembered"] = known.get(endpoint, set()) - gate
        except UNREADABLE as exc:
            f["error"] = f"{type(exc).__name__}: {exc}"
        files.append(f)
    return files


def plan(files: list) -> list:
    """Requests in order: BTC and ETH of every endpoint, then the rest of every endpoint.

    One request holds at most CHUNK symbols that share a start day. An alt the previous run recorded as rejected is
    asked for alone, after the chunks of its endpoint: in a chunk it would sink the others and cost a split again.
    """
    gate, rest = [], []
    for f in files:
        if "error" in f:
            continue
        inverse = {v: k for k, v in (f["payload"].get("symbols") or {}).items()}
        groups, alone = {}, []
        for symbol, start in f["state"]["starts"].items():
            if symbol in f["remembered"]:
                alone.append((f, [symbol], start))
                continue
            groups.setdefault((inverse.get(symbol) in GATE, start), []).append(symbol)
        # the common one-day gap first; a symbol that lags further is refilled after it
        for (is_gate, start), symbols in sorted(groups.items(), key=lambda kv: -kv[0][1]):
            for i in range(0, len(symbols), CHUNK):
                (gate if is_gate else rest).append((f, symbols[i:i + CHUNK], start))
        rest.extend(sorted(alone, key=lambda request: -request[2]))
    return gate + rest


def merge(f: dict, symbols: list, rows: list, end: int) -> tuple:
    """Append each series' new bars, filtered by that series' own last bar.

    Returns the bars added and the symbols still short of `end`: a bar the vendor did not send stays a gap.
    """
    got = {}
    for row in rows:
        got.setdefault(row.get("symbol"), []).extend(row.get("history") or [])
    wanted = set(symbols)
    added, short = 0, []
    for i, last in f["state"]["todo"].items():
        series = f["payload"]["data"][i]
        if series["symbol"] not in wanted:
            continue
        fresh, seen = [], set()
        bars = [b for b in got.get(series["symbol"], []) if isinstance(b.get("t"), (int, float))]
        for bar in sorted(bars, key=lambda b: b["t"]):
            # drop an in-progress bar if the vendor stamped today
            if last < bar["t"] <= end and bar["t"] not in seen:
                seen.add(bar["t"])
                fresh.append(bar)
        series["history"].extend(fresh)
        added += len(fresh)
        if day(fresh[-1]["t"] if fresh else last) < end:
            short.append(series["symbol"])
    return added, short


def note_429(endpoint: str, cost: int, header, wait_s: float, now: float) -> None:
    """Say how much of the minute the box itself used; a small number means the pressure is from outside."""
    try:
        used, _ = rate_budget.coinalyze_usage(now=now)
    except OSError:
        used = "?"
    line = (f"{endpoint}: 429 on {cost} symbols, Retry-After {header or 'none'}, box used {used} of "
            f"{rate_budget.COINALYZE_PER_MINUTE} in the last 60 s; next try in {wait_s:.0f}s")
    print(f"  {line}", flush=True)
    try:
        LOG_429.parent.mkdir(parents=True, exist_ok=True)
        with open(LOG_429, "a") as log:
            log.write(time.strftime("%Y-%m-%dT%H:%M:%SZ ", time.gmtime(now)) + line + "\n")
    except OSError:
        pass


def fetch_chunk(endpoint, symbols, params, fetch, deadline_at, clock, sleep, counts):
    """One request, sent again through 429s until the deadline and once more after any other failure, except one
    symbol alone answered 400, 404 or 422: that is the vendor's answer, and asking again would get it again.

    Returns (rows, None, None), or (None, why it stopped, the HTTP code when the last answer was one of REJECTS).
    """
    backoff, failed = 0.0, False
    while True:
        if clock() >= deadline_at or not rate_budget.wait_coinalyze(
                len(symbols), deadline=deadline_at, clock=clock, sleep=sleep):
            return None, "deadline", None
        counts["requests"] += 1
        counts["symbol_calls"] += len(symbols)
        try:
            return fetch(endpoint, params), None, None
        except urllib.error.HTTPError as exc:
            if exc.code == 429:
                now = clock()
                header = exc.headers.get("Retry-After") if exc.headers else None
                wait_s = rate_budget.retry_after(header, now=now)
                backoff = max(wait_s + 1, backoff * 2)
                # the box waits as long as this copy does: a copy started meanwhile (the pre-2026-12-10 scheduler
                # re-fires every minute of hour 05 on a non-zero exit) would otherwise poke the vendor after 61 s
                resume = rate_budget.coinalyze_cooldown(backoff, now=now)
                note_429(endpoint, len(symbols), header, resume - now, now)
                if resume > deadline_at:
                    return None, "429 past the deadline", None
                sleep(resume - now)
                continue
            error = exc
        except (OSError, ValueError, http.client.HTTPException) as exc:
            error = exc  # network, timeout, or a body that is not the expected JSON
        code = error.code if isinstance(error, urllib.error.HTTPError) and error.code in REJECTS else None
        if code and len(symbols) == 1:
            return None, f"rejected: {error}", code
        if failed:
            return None, f"failed twice: {error}", code
        failed = True
        print(f"  {endpoint}: {error}; retrying once in {PAUSE}s", flush=True)
        if clock() + PAUSE > deadline_at:
            return None, f"deadline, after {error}", None
        sleep(PAUSE)


def send(f, symbols, start, end, fetch, deadline_at, clock, sleep, counts) -> tuple:
    """One request for `symbols` of file f, merged and saved as it comes back. Returns (outcome, why):

    'saved'; 'rejected' (the vendor answered 400, 404 or 422: twice for a chunk, once for one symbol alone, which is
    then recorded in f["rejected"]); 'failed' (twice, otherwise than by 429); or 'stop' (the deadline, or a 429 past
    it).
    """
    endpoint = f["endpoint"]
    params = {"symbols": ",".join(symbols), "interval": "daily", "from": start, "to": end}
    if endpoint in USD:
        params["convert_to_usd"] = USD[endpoint]
    # the old line's '<endpoint>: <from> -> <to> (N symbols)' first: box_report.py and the box greps parse it
    head = (f"{endpoint}: {start} -> {end} ({len(symbols)} symbols) {iso(start)}..{iso(end)}, "
            f"{(end - start) // DAY + 1} days,")
    rows, why, code = fetch_chunk(endpoint, symbols, params, fetch, deadline_at, clock, sleep, counts)
    if rows is None:
        print(f"{head} not saved, {why}: {','.join(symbols)}", flush=True)
        if code:
            if len(symbols) == 1:
                f.setdefault("rejected", {})[symbols[0]] = code
            return "rejected", why
        return ("failed" if why.startswith("failed twice") else "stop"), why
    f["unsaved"] = True
    added, short = merge(f, symbols, rows, end)
    f.setdefault("short", set()).update(short)
    write_atomic(f["path"], json.dumps(f["payload"]))
    f["unsaved"] = False
    gap = f"; no bar through {iso(end)} for {','.join(short)}" if short else ""
    print(f"{head} saved {added} bars: {','.join(symbols)}{gap}", flush=True)
    return "saved", None


def split(f, symbols, start, end, fetch, deadline_at, clock, sleep, counts) -> tuple:
    """Each symbol of a chunk the vendor rejected as a whole, asked for alone in the chunk's order. Returns
    (outcome, why) for the chunk: 'saved' when any came back, 'failed' when none did (each rejected alone or failed
    otherwise: a vendor answering 404 to everything looks like this), and 'stop' at the deadline or a 429 past it."""
    print(f"  {f['endpoint']}: the vendor rejected {len(symbols)} symbols as one request; asking for each alone",
          flush=True)
    outcomes, failed_why = [], None
    for k, symbol in enumerate(symbols):
        outcome, why = send(f, [symbol], start, end, fetch, deadline_at, clock, sleep, counts)
        if outcome == "stop":
            return "stop", f"{why} ({k} of the {len(symbols)} symbols asked for alone)"
        outcomes.append(outcome)
        failed_why = why if outcome == "failed" else failed_why
    if "saved" in outcomes:
        return "saved", None
    return "failed", failed_why or f"the vendor rejected each of the {len(symbols)} symbols alone"


def refresh(files, end, fetch, deadline_at, clock, sleep, counts) -> None:
    """Send the planned requests in order, saving the endpoint file after each.

    A 429 past the deadline, or the deadline itself, stops the run. A chunk of several symbols the vendor rejects
    (400, 404 or 422, twice) is split and each symbol asked for alone. A chunk that failed twice otherwise, or a split
    that got nothing back, is skipped, so one bad answer cannot block every chunk after it; three in a row stop the
    run, since the vendor is then down. A lone request the vendor rejected neither counts toward the three nor clears
    the count.
    """
    todo = plan(files)
    failures = 0
    for n, (f, symbols, start) in enumerate(todo):
        outcome, why = send(f, symbols, start, end, fetch, deadline_at, clock, sleep, counts)
        if outcome == "rejected" and len(symbols) > 1:
            outcome, why = split(f, symbols, start, end, fetch, deadline_at, clock, sleep, counts)
        if outcome == "saved":
            failures = 0
        elif outcome == "failed" and failures < 2:
            failures += 1
        elif outcome != "rejected":
            print(f"stopped: {why}; {len(todo) - n} of {len(todo)} requests left for the next run", flush=True)
            return


def excused(payload: dict, asked: set, state: dict, end: int) -> list:
    """Alts among `asked` still without yesterday's bar while the file has it for other series: the vendor published
    the day and does not serve these (they came back without it, or were rejected when asked for alone)."""
    lasts = list(state["live"].values())
    if not lasts or day(max(lasts)) < end:
        return []  # nobody has yesterday: the vendor has not published it, so every gap is still behind
    inverse = {v: k for k, v in (payload.get("symbols") or {}).items()}
    return sorted({payload["data"][i]["symbol"] for i, t in state["live"].items()
                   if day(t) < end and payload["data"][i]["symbol"] in asked
                   and inverse.get(payload["data"][i]["symbol"]) not in GATE})


def summary(status: str, behind: dict, requests: int, symbol_calls: int) -> str:
    return (f"SUMMARY coinalyze status={status} behind={json.dumps(behind, separators=(',', ':'))} "
            f"requests={requests} symbol_calls={symbol_calls}")


def report(files, end, counts, clock) -> str:
    """Print the SUMMARY and write ops/coinalyze_status.json from what the files now hold. Returns the status."""
    now = clock()
    endpoints, behind = {}, {}
    for f in files:
        if "error" not in f:
            try:
                # a save that failed after its merge: report what the disk holds, not what memory does
                payload = read_payload(f["path"]) if f.get("unsaved") else f["payload"]
                state = assess(payload, end)
            except UNREADABLE as exc:
                f["error"] = f"{type(exc).__name__}: {exc}"
        if "error" in f:
            # nothing is known about an unreadable file: a gap, not a guess
            endpoints[f["endpoint"]] = {"last_day": None, "live": None, "dead": None, "series": None}
            behind[f["endpoint"]] = None
            continue
        gone = excused(payload, f.get("short") or set(), state, end)
        codes = f.get("rejected") or {}
        refused = excused(payload, set(codes), state, end)
        # rejected in the previous run too: the vendor's answer, not an outage of a minute
        again = [s for s in refused if s in f.get("remembered", ())]
        once = [s for s in refused if s not in again]
        lagging = [day(t) for i, t in state["live"].items()
                   if payload["data"][i]["symbol"] not in gone and payload["data"][i]["symbol"] not in again]
        oldest = min(lagging) if lagging else None
        last_day = iso(oldest) if oldest is not None else None
        endpoints[f["endpoint"]] = {"last_day": last_day, "live": len(state["live"]),
                                    "dead": state["dead"], "series": state["series"]}
        if gone:
            endpoints[f["endpoint"]]["unserved"] = gone
            print(f"{f['endpoint']}: no bar for {iso(end)} from the vendor for {','.join(gone)} "
                  f"(other series have it); not counted behind", flush=True)
        for key, symbols, verdict in (("rejected", again, "not counted behind"),
                                      ("rejected_once", once, "the first time, so still counted behind until the "
                                                              "next run gets the same answer")):
            if not symbols:
                continue
            endpoints[f["endpoint"]][key] = [{"symbol": s, "http": codes[s]} for s in symbols]
            by_code = {}
            for s in symbols:
                by_code.setdefault(codes[s], []).append(s)
            answers = " and ".join(f"{code} for {','.join(syms)}" for code, syms in sorted(by_code.items()))
            print(f"{f['endpoint']}: the vendor answers {answers} (other series have {iso(end)}); {verdict}",
                  flush=True)
        if oldest is None or oldest < end:
            behind[f["endpoint"]] = last_day
    status = "behind" if behind else "current"
    try:
        _, until = rate_budget.coinalyze_usage(now=now)
    except OSError:
        until = None
    print(summary(status, behind, counts["requests"], counts["symbol_calls"]), flush=True)
    record = {"ts": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now)), "ts_epoch": int(now),
              "status": status, "behind": behind, "endpoints": endpoints,
              "retry_after_epoch": int(math.ceil(until)) if until else None}
    STATUS.parent.mkdir(parents=True, exist_ok=True)
    write_atomic(STATUS, json.dumps(record, indent=1))
    return status


def take_lock(wait_s: float, clock, sleep):
    """The fd holding ops/locks/refresh_coinalyze.lock, or None when another copy still holds it after wait_s."""
    LOCK.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(LOCK, os.O_RDWR | os.O_CREAT, 0o644)
    give_up = clock() + wait_s
    while True:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            left = give_up - clock()
            if left <= 0:
                os.close(fd)
                return None
            sleep(min(5.0, left))
            continue
        try:  # the lock file carries the pid, so ops can see which copy holds it; a full disk only loses the pid
            os.ftruncate(fd, 0)
            os.write(fd, str(os.getpid()).encode())
        except OSError:
            pass
        return fd


def main(argv=None, fetch=None, clock=time.time, sleep=time.sleep) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--deadline", type=float, default=780,
                    help="stop starting new requests this many seconds after the process started")
    ap.add_argument("--wait-lock", type=float, default=0,
                    help="wait up to this long for another copy to finish, then exit 75 as busy")
    args = ap.parse_args(argv)
    deadline_at = clock() + args.deadline
    counts = {"requests": 0, "symbol_calls": 0}

    lock = take_lock(args.wait_lock, clock, sleep)
    if lock is None:
        # the running copy writes the status file; writing 'busy' here could overwrite its newer one
        print(f"busy: another refresh_coinalyze holds {LOCK.name}; no request sent", flush=True)
        print(summary("busy", {}, 0, 0), flush=True)
        return EX_TEMPFAIL
    try:
        # daily bars are stamped at 00:00 UTC of the completed day; stop at yesterday
        end = day(clock()) - DAY
        files = load(end, remembered())  # before report() writes this run's status over the previous one
        try:
            for f in files:
                if "error" in f:
                    print(f"{f['endpoint']}: cannot read {f['path'].name} ({f['error']}); left as it is, not "
                          f"refreshed", flush=True)
                    continue
                state = f["state"]
                last_day = iso(state["last_day"]) if state["last_day"] is not None else "none"
                print(f"{f['endpoint']}: {state['series']} series, {len(state['live'])} live, {state['dead']} dead, "
                      f"{len(state['todo'])} behind, complete through {last_day}", flush=True)
            if any(f["state"]["todo"] for f in files if "error" not in f):
                if fetch is None:
                    key = load_key()
                    fetch = lambda endpoint, params: get(endpoint, params, key)  # noqa: E731
                refresh(files, end, fetch, deadline_at, clock, sleep, counts)
        finally:
            status = report(files, end, counts, clock)
        if any("error" in f for f in files):
            return 1  # a file no rerun can fix: a crash for the caller, not work left (75)
        return 0 if status == "current" else EX_TEMPFAIL
    finally:
        os.close(lock)


if __name__ == "__main__":
    sys.exit(main())
