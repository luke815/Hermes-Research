"""Pull the free flow and macro series (plan item P1 of research/OBJECTIVE_2026-11-19.md) and publish them to the dashboard.

Sources, no keys needed:
  FRED CSV endpoint  https://fred.stlouisfed.org/graph/fredgraph.csv?id=<ID>
      DTWEXBGS broad dollar index, DFII10 10y real yield, WALCL Fed balance sheet (weekly), SP500, NASDAQCOM, VIXCLS, DGS10
  DefiLlama          https://stablecoins.llama.fi/stablecoincharts/all?stablecoin=<1|2>   (1 = USDT, 2 = USDC) circulating supply
Writes data/macro/<ID>.csv and data/macro/usdt.json, usdc.json (raw), then merges the readings into the dashboard
file under series.macro_* aligned to the dates already in dashboard/data.json, with a units line each (UNITS below).
A FRED value is carried forward from its last print for at most FILL_DAYS (7) days: enough for weekends, holidays
and WALCL's weekly cadence, and a series FRED stops printing goes null a week after its last print instead of
repeating it (the page then shows the last value with its own date). The stablecoin supply is not carried forward:
  macro_stable_supply   USDT + USDC circulating, USD
  macro_dxy             broad dollar index level
  macro_real10          10y real yield, percent
  macro_fed_bs          Fed balance sheet, weekly
  macro_spx, macro_ndx  S&P 500 and Nasdaq closes
  macro_vix             VIX close
  macro_us10y           10y nominal yield, percent
Spot BTC ETF flows are NOT here: Farside blocks scripted reads and CoinGlass needs a key (see OBJECTIVE P1).

Why every FRED series timed out from 2026-12-12 to 12-17 (each recover run ended macro with exit 2, seven series
failed, "The read operation timed out"): the User-Agent. Tried from another machine on 2026-12-17: FRED connects and
then never answers a request that calls itself only 'hermes-macro-pull/1.0' (or 'macro-pull/1.0'; over HTTP/2 the
stream is reset), and answers the same request in 8 to 10 seconds when the agent starts with the HTTP library's own
name. So the agent is now both, 'Python-urllib/3.x hermes-macro-pull/1.0': what the client is, and who is asking.
FRED's robots.txt lets every robot read the endpoint, one request a second.

The pull: every source is tried once, then the ones that failed again after BACKOFF, up to TRIES times, all inside
DEADLINE seconds. A download replaces the saved file only when it is whole, parses as that series and is no step back
from the file it replaces (check_step_back), so an error page served with status 200, a body cut short or a reply with
only the newest few rows leaves the last good file.

Ages are counted from the last print in the file, never from the carried value, in business days (US federal holidays
left out). More than STALE_BD is stale; a missing file is too. The last line is for recover's record:
  SUMMARY macro_pull stale=<names or none> failed=<names or none> age: DGS10 2bd (12-15), WALCL 6bd (12-09, weekly), ...
Run daily after build_data_json. Exit 0 when every source was fetched, 2 when one or more failed and the last good
files are recent enough, 3 when a series is stale whether or not its download worked (recover records a FAIL),
anything else on failure. Raw files are written tmp, synced and renamed. The files in data/macro are declared to
data_guard against data/macro (its manifest was taken on the box on 2026-12-10); a declaration that fails is reported
in failed_sources (exit 2), never a dead run. dashboard/data.json lives in the dashboard repository and is not declared.
"""

from __future__ import annotations

import http.client
import io
import json
import os
import sys
import time
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone

import numpy as np
import pandas as pd
from pandas.tseries.holiday import USFederalHolidayCalendar

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "scripts"))
OUT = os.path.join(ROOT, "data", "macro")
DASH = os.path.join(ROOT, "dashboard", "data.json")
FRED = {"DTWEXBGS": "macro_dxy", "DFII10": "macro_real10", "WALCL": "macro_fed_bs", "SP500": "macro_spx",
        "NASDAQCOM": "macro_ndx", "VIXCLS": "macro_vix", "DGS10": "macro_us10y"}
LLAMA = {"usdt": 1, "usdc": 2}
UNITS = {"macro_stable_supply": "USDT + USDC circulating, USD (DefiLlama)", "macro_dxy": "FRED DTWEXBGS, index level",
         "macro_real10": "FRED DFII10, percent", "macro_fed_bs": "FRED WALCL, millions USD, weekly, carried up to 7 days",
         "macro_spx": "FRED SP500 close", "macro_ndx": "FRED NASDAQCOM close", "macro_vix": "FRED VIXCLS close",
         "macro_us10y": "FRED DGS10, percent"}
FILL_DAYS = 7  # a FRED print is carried at most this many days: a weekend, a holiday, WALCL's week, never longer
STALE_BD = 5  # business days since a series' last print; more than this is stale
# Published once a week, a business day after the last day they cover: WALCL (H.4.1) on Thursday for Wednesday, DTWEXBGS
# (H.10) on Monday for the week to Friday. Just before the next release the last print is 6 business days old with
# nothing wrong, so these two get one day more.
WEEKLY = ("WALCL", "DTWEXBGS")

DEADLINE = 300  # seconds for the whole pull: from 2026-12-12 FRED stopped answering the box, and 9 sources x 3 tries
# x 120 s ran every recover macro step into its 900 s kill with nothing printed
TIMEOUT = 30  # seconds one wait on the network may last; FRED takes about 10 to build a full series
TRIES = 4  # per source
BACKOFF = (10, 30, 60)  # seconds before the second, third and fourth try
KEEP = 0.9  # a download with fewer values than this share of the saved file's is refused. SP500 is the last ten years
# only, so a good reply can be a few values shorter than the one before
PACE = 1  # seconds between two requests to one host: FRED's robots.txt asks for it (Crawl-delay: 1)
MIN_TRY = 5  # no request is started with less than this left of DEADLINE
AGENT = "hermes-macro-pull/1.0"
# FRED only: DefiLlama has answered AGENT on every run, and a change there could only break it
AGENTS = {"fred.stlouisfed.org": f"Python-urllib/{sys.version_info[0]}.{sys.version_info[1]} {AGENT}"}
STARTED = None  # set by main(); a pull outside a run has the whole DEADLINE
FAILED = []  # "<name>: <why>", one per source that was not fetched (and data_guard)


def left():
    """Seconds left of the pull's budget."""
    return DEADLINE if STARTED is None else DEADLINE - (time.monotonic() - STARTED)


# ---------------------------------------------------------------- what a source's bytes must be
def parse_fred(fid, data):
    """The prints of a fredgraph.csv body, blanks dropped. ValueError when it is not this series: FRED's maintenance
    page, say, which would otherwise replace the last good file."""
    f = pd.read_csv(io.BytesIO(data))
    if len(f.columns) != 2 or "date" not in str(f.columns[0]).lower() or f.columns[1] != fid:
        raise ValueError(f"not a {fid} CSV, it starts {data[:40]!r}")
    s = pd.Series(pd.to_numeric(f[fid], errors="coerce").values, index=pd.to_datetime(f[f.columns[0]])).dropna()
    if s.empty:
        raise ValueError(f"{fid} has no value")
    return s


def parse_llama(data):
    """Circulating USD by day from a stablecoincharts body. Raises when a row is not one."""
    s = pd.Series({pd.Timestamp(time.strftime("%Y-%m-%d", time.gmtime(int(r["date"])))): float(r["totalCirculating"]["peggedUSD"])
                   for r in json.loads(data)})
    if s.empty:
        raise ValueError("no rows")
    return s.sort_index()


def parse(name, data):
    return parse_fred(name, data) if name in FRED else parse_llama(data)


def path_of(name):
    return os.path.join(OUT, name + (".csv" if name in FRED else ".json"))


def url_of(name):
    return (f"https://fred.stlouisfed.org/graph/fredgraph.csv?id={name}" if name in FRED else
            f"https://stablecoins.llama.fi/stablecoincharts/all?stablecoin={LLAMA[name]}")


# ---------------------------------------------------------------- the pull
def ask(url):
    """One request: the whole body, or an exception. The body is read as it comes, so one that trickles cannot outlive
    the budget, and one shorter than its Content-Length is an error (read in pieces, http.client does not say so)."""
    agent = AGENTS.get(urllib.parse.urlsplit(url).hostname, AGENT)
    req = urllib.request.Request(url, headers={"User-Agent": agent})
    parts = []
    with urllib.request.urlopen(req, timeout=min(TIMEOUT, left())) as r:
        while chunk := r.read1(1 << 16):
            parts.append(chunk)
            if left() <= 0:
                raise TimeoutError(f"the {DEADLINE} s budget ended during the download")
        short = getattr(r, "length", None)
    if short:
        raise http.client.IncompleteRead(b"".join(parts), short)
    return b"".join(parts)


def check_step_back(name, got):
    """ValueError when a reply is whole and well formed but holds less than the saved file: its last print is older, or
    it has far fewer values. Three good rows would otherwise replace twenty years with exit 0 and every age fresh, and
    data_guard would not object, since this script declares its own writes. With no saved file, or one that cannot be
    read, there is nothing to lose and any reply of the series is taken."""
    old = saved(name) if os.path.exists(path_of(name)) else None
    if old is None:
        return
    if got.index[-1] < old.index[-1]:
        raise ValueError(f"the reply ends {got.index[-1].date()}, the saved file {old.index[-1].date()}; kept the file")
    if len(got) < KEEP * len(old):
        raise ValueError(f"the reply has {len(got)} values, the saved file {len(old)}; kept the file")


def store(path, data):
    """tmp, synced, renamed: a write cut short (full disk, 2026-11-29) must leave yesterday's file whole, not a CSV
    missing its newest rows that the forward fill below would then paper over."""
    tmp = f"{path}.{os.getpid()}.tmp"
    try:
        with open(tmp, "wb") as fh:
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.remove(tmp)


def pull(names):
    """Fetch every source into its file. One round asks each of them once, so a series that hangs costs the others
    nothing but time; the next round, after BACKOFF, asks those that failed. A source not fetched by TRIES or by the
    end of the budget goes into FAILED with its last error and keeps the file it had. A disk error is not retried: the
    download worked and the disk is as full a minute later."""
    todo, why, tries, last_host = list(names), {}, dict.fromkeys(names, 0), None
    for attempt in range(TRIES):
        if attempt:
            wait = BACKOFF[attempt - 1]
            if left() - wait < MIN_TRY:
                break
            print(f"macro_pull: {len(todo)} to ask again in {wait} s: {', '.join(todo)}", flush=True)
            time.sleep(wait)
        again = []
        for i, name in enumerate(todo):
            if left() < MIN_TRY:
                again = todo[i:] + again
                break
            url = url_of(name)
            host = urllib.parse.urlsplit(url).hostname
            if host == last_host:
                time.sleep(PACE)
            last_host = host
            tries[name] += 1
            t0 = time.monotonic()
            try:
                data = ask(url)
                got = parse(name, data)
                check_step_back(name, got)
                newest = got.index[-1].date()
            except Exception as exc:  # noqa: BLE001 - whatever it is, it is tried again, then reported
                why[name] = f"{type(exc).__name__}: {str(exc)[:120]}"
                print(f"macro_pull: {name} try {tries[name]} failed after {time.monotonic() - t0:.0f} s, {why[name]}",
                      flush=True)
                again.append(name)
                continue
            try:
                store(path_of(name), data)
            except OSError as exc:
                FAILED.append(f"{name}: not saved, {type(exc).__name__}: {str(exc)[:120]}")
                print(f"macro_pull: {FAILED[-1]}", flush=True)
                continue
            print(f"macro_pull: {name} {len(data)} bytes in {time.monotonic() - t0:.0f} s, last print {newest}", flush=True)
        todo = again
        if not todo:
            break
    for name in todo:
        FAILED.append(f"{name}: " + (f"{why[name]} ({tries[name]} {'try' if tries[name] == 1 else 'tries'})" if name in why else
                                     f"not asked, the {DEADLINE} s budget was used up"))


# ---------------------------------------------------------------- what is on disk, and how old it is
def saved(name):
    """The series in its saved file, or None when there is none or it cannot be read."""
    try:
        with open(path_of(name), "rb") as fh:
            return parse(name, fh.read())
    except (OSError, ValueError, KeyError, TypeError) as exc:
        print(f"macro_pull: no usable {os.path.basename(path_of(name))}, {type(exc).__name__}: {str(exc)[:120]}", flush=True)
        return None


def business_days(last, today):
    """US business days after `last`, up to and including `today`: 0 on the day itself and over the weekend after a
    Friday."""
    holidays = USFederalHolidayCalendar().holidays(str(last), str(today)).values.astype("datetime64[D]")
    return int(np.busday_count(last + timedelta(days=1), today + timedelta(days=1), holidays=holidays)) if today > last else 0


def ages(have, today):
    """{name: {"last_print", "value", "age_bd", "stale"}} for every source, from the file itself; a source with no
    usable file has None and is stale."""
    out = {}
    for name in (*FRED, *LLAMA):
        s = have.get(name)
        if s is None:
            out[name] = {"last_print": None, "value": None, "age_bd": None, "stale": True}
            continue
        last = s.index[-1].date()
        bd = business_days(last, today)
        out[name] = {"last_print": last.isoformat(), "value": float(s.iloc[-1]), "age_bd": bd,
                     "stale": bd > STALE_BD + (name in WEEKLY)}
    return out


def age_text(name, row):
    if row["age_bd"] is None:
        return f"{name} no file"
    return f"{name} {row['age_bd']}bd ({row['last_print'][5:]}{', weekly' if name in WEEKLY else ''})"


def on_dates(s, dates, limit=FILL_DAYS):
    """s on the dashboard's daily dates, each print carried forward at most limit days, never past that."""
    return s.reindex(dates.union(s.index)).ffill(limit=limit).reindex(dates)


def declare_writes(out_dir, dash_path):
    """Record the files this pull rewrote, against the directory they live in.

    record_write resolves names relative to the directory it is given, so the
    directory has to be data/macro and the names have to be bare filenames.
    Passing the script's own name, or absolute paths, raises and the daily
    refresh reports macro as failed even though the files were written.
    """
    from data_guard import record_write
    names = [f for f in os.listdir(out_dir) if os.path.isfile(os.path.join(out_dir, f))]
    record_write("data/macro", names, "macro_pull: daily macro and stablecoin pull")


def main(today=None):
    global STARTED
    STARTED = time.monotonic()
    today = today or datetime.now(timezone.utc).date()
    os.makedirs(OUT, exist_ok=True)
    pull([*LLAMA, *FRED])  # DefiLlama first: it answers in a second, and seven FRED timeouts must not use up its time
    have = {name: saved(name) for name in (*FRED, *LLAMA)}
    with open(DASH) as fh:
        dash = json.load(fh)
    dates = pd.to_datetime(dash["series"]["date"])
    out = {key: on_dates(have[fid], dates) for fid, key in FRED.items() if have[fid] is not None}
    if all(have[name] is not None for name in LLAMA):
        out["macro_stable_supply"] = (have["usdt"] + have["usdc"]).reindex(dates)
    if not out:
        raise SystemExit("macro_pull: no source could be read; " + "; ".join(FAILED))
    series = {k: [None if pd.isna(x) else float(x) for x in v.values] for k, v in out.items()}
    try:
        from dashboard_io import locked, read, write_atomic
        with locked(DASH):  # read-modify-write under the dashboard lock so no other writer's keys are lost
            cur = read(DASH)
            cur.setdefault("series", {}).update(series)
            cur["macro_units"] = UNITS
            cur.setdefault("meta", {}).setdefault("as_of", {})["macro"] = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
            write_atomic(DASH, cur)
    except ImportError:  # older checkout without dashboard_io: write in place
        dash["series"].update(series)
        dash["macro_units"] = UNITS
        with open(DASH, "w") as fh:
            json.dump(dash, fh)
    try:
        declare_writes(OUT, DASH)
    except (Exception, SystemExit) as exc:  # the files are written; a guard problem is reported, not a dead run
        FAILED.append(f"data_guard: {exc}")
    report = ages(have, today)
    stale = [name for name, row in report.items() if row["stale"]]
    failed = [f.split(":", 1)[0] for f in FAILED]
    # the print's own date and age: until 2026-12-17 'last' was read after the forward fill, so a file a week old
    # showed yesterday's date
    print(json.dumps({"written": list(series), "prints": report, "failed_sources": FAILED}))
    # last, and first in recover's record, which cuts at 400 characters: what is stale and what failed, then every age
    print(f"SUMMARY macro_pull stale={','.join(stale) or 'none'} failed={','.join(failed) or 'none'} age: "
          + ", ".join(age_text(name, row) for name, row in report.items()) + (f" first={FAILED[0][:120]}" if FAILED else ""))
    if stale:  # the scheduler keeps the end of the output, and posts the last 120 characters of it
        print("macro_pull: stale " + ", ".join(age_text(name, report[name]) for name in stale))
    if stale or FAILED:
        sys.exit(3 if stale else 2)


if __name__ == "__main__":
    main()
