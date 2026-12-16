"""Pull the free flow and macro series (plan item P1 of research/OBJECTIVE_2026-11-19.md) and publish them to the dashboard.

Sources, no keys needed:
  FRED CSV endpoint  https://fred.stlouisfed.org/graph/fredgraph.csv?id=<ID>
      DTWEXBGS broad dollar index, DFII10 10y real yield, WALCL Fed balance sheet (weekly), SP500, NASDAQCOM, VIXCLS, DGS10
  DefiLlama          https://stablecoins.llama.fi/stablecoincharts/all?stablecoin=<1|2>   (1 = USDT, 2 = USDC) circulating supply
Writes data/macro/<ID>.csv and data/macro/usdt.json, usdc.json (raw), then merges the readings into the dashboard
file under series.macro_* aligned to the dates already in dashboard/data.json, with a units line each (UNITS below).
A FRED value is carried forward from its last print for at most FILL_DAYS (7) days: enough for weekends, holidays
and WALCL's weekly cadence, and a series FRED stops printing goes null a week after its last print instead of
repeating it (the page then shows the last value with its own date; the printed 'last' is after the fill). The
stablecoin supply is not carried forward:
  macro_stable_supply   USDT + USDC circulating, USD
  macro_dxy             broad dollar index level
  macro_real10          10y real yield, percent
  macro_fed_bs          Fed balance sheet, weekly
  macro_spx, macro_ndx  S&P 500 and Nasdaq closes
  macro_vix             VIX close
  macro_us10y           10y nominal yield, percent
Spot BTC ETF flows are NOT here: Farside blocks scripted reads and CoinGlass needs a key (see OBJECTIVE P1).
Run daily after build_data_json. Exit 0 when every source was fetched, 2 when one or more failed (named in
failed_sources; the previous file is used where there is one), anything else on failure. Raw files are written tmp,
synced and renamed. The files in data/macro are declared to data_guard against data/macro (its manifest was taken on
the box on 2026-12-10); a declaration that fails is reported in failed_sources (exit 2), never a dead run.
dashboard/data.json lives in the dashboard repository and is not declared.
"""

from __future__ import annotations

import http.client
import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone

import pandas as pd

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "scripts"))
OUT = os.path.join(ROOT, "data", "macro")
DASH = os.path.join(ROOT, "dashboard", "data.json")
FRED = {"DTWEXBGS": "macro_dxy", "DFII10": "macro_real10", "WALCL": "macro_fed_bs", "SP500": "macro_spx",
        "NASDAQCOM": "macro_ndx", "VIXCLS": "macro_vix", "DGS10": "macro_us10y"}
UNITS = {"macro_stable_supply": "USDT + USDC circulating, USD (DefiLlama)", "macro_dxy": "FRED DTWEXBGS, index level",
         "macro_real10": "FRED DFII10, percent", "macro_fed_bs": "FRED WALCL, millions USD, weekly, carried up to 7 days",
         "macro_spx": "FRED SP500 close", "macro_ndx": "FRED NASDAQCOM close", "macro_vix": "FRED VIXCLS close",
         "macro_us10y": "FRED DGS10, percent"}
FILL_DAYS = 7  # a FRED print is carried at most this many days: a weekend, a holiday, WALCL's week, never longer


DEADLINE = 300  # seconds for the whole pull: from 2026-12-12 FRED stopped answering the box, and 9 sources x 3 tries
# x 120 s ran every recover macro step into its 900 s kill with nothing printed
STARTED = None  # set by main(); a fetch outside a run has no deadline
DOWN = {}  # host -> why, once a host failed every try over the network: its other series are not asked again


def past_deadline():
    return STARTED is not None and time.monotonic() - STARTED > DEADLINE


def unreachable(exc):
    """The request never got an answer: a timeout, a refused or reset connection, DNS, TLS, a cut-off body. An HTTP
    status (a 404 for one series id, a 429) or a short body is an answer about that one series, not the host."""
    if isinstance(exc, urllib.error.HTTPError):
        return False
    return isinstance(exc, (OSError, http.client.HTTPException))


def fetch(url, path, timeout=30, tries=2):
    """Download to path with retries; on repeated failure keep yesterday's file and report it, so one slow source
    (FRED timed out on the first scheduled run) does not fail the whole pull. A host that gave no answer on every try
    is not asked again in this run, and no request (a retry included) is started after DEADLINE: the stale files are
    used and the exit is 2. Worst case: DEADLINE plus one try of a fetch started just before it."""
    host = urllib.parse.urlsplit(url).hostname
    name = os.path.basename(path)
    if host in DOWN or past_deadline():
        why = DOWN.get(host) or f"pull deadline {DEADLINE}s reached"
        FAILED.append(f"{name}: skipped, {why}")
        print(f"macro_pull: {name} skipped ({why})", flush=True)
        return os.path.exists(path)
    last, made, no_answer = None, 0, 0
    # tmp, synced, renamed: a write cut short (full disk, 2026-11-29) must leave yesterday's file whole, not a
    # CSV missing its newest rows that the forward fill below would then paper over
    tmp = f"{path}.{os.getpid()}.tmp"
    for attempt in range(tries):
        network = True
        made += 1
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "hermes-macro-pull/1.0"})
            with urllib.request.urlopen(req, timeout=timeout) as r:
                data = r.read()
            if len(data) < 200:
                raise RuntimeError(f"{len(data)} bytes")
            network = False  # from here a failure is the box's disk, not the host
            with open(tmp, "wb") as fh:
                fh.write(data)
                fh.flush()
                os.fsync(fh.fileno())
            os.replace(tmp, path)
            print(f"macro_pull: {name} {len(data)} bytes", flush=True)
            return True
        except Exception as exc:  # noqa: BLE001 - any network failure is retried, then reported
            last = exc
            no_answer += network and unreachable(exc)
            if os.path.exists(tmp):
                os.remove(tmp)
            if attempt + 1 < tries:
                if past_deadline():
                    break
                time.sleep(5 * (attempt + 1))
    FAILED.append(f"{name}: {type(last).__name__}: {str(last)[:120]}")
    if no_answer == made:
        DOWN[host] = f"{host} gave no answer on {made} tr{'y' if made == 1 else 'ies'} ({type(last).__name__})"
    print(f"macro_pull: {name} failed, {type(last).__name__}: {str(last)[:120]}", flush=True)
    return os.path.exists(path)  # stale file still usable


FAILED = []


def fred_series(fid):
    f = pd.read_csv(os.path.join(OUT, fid + ".csv"))
    f.columns = ["date", "v"]
    f["v"] = pd.to_numeric(f["v"], errors="coerce")
    return pd.Series(f["v"].values, index=pd.to_datetime(f["date"])).dropna()


def on_dates(s, dates, limit=FILL_DAYS):
    """s on the dashboard's daily dates, each print carried forward at most limit days, never past that."""
    return s.reindex(dates.union(s.index)).ffill(limit=limit).reindex(dates)


def llama_series(name):
    j = json.load(open(os.path.join(OUT, name + ".json")))
    s = pd.Series({pd.Timestamp(time.strftime("%Y-%m-%d", time.gmtime(int(r["date"])))): r["totalCirculating"]["peggedUSD"] for r in j})
    return s[~s.index.duplicated(keep="last")].sort_index()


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


def main():
    global STARTED
    STARTED = time.monotonic()
    os.makedirs(OUT, exist_ok=True)
    have = {}
    for fid in FRED:
        have[fid] = fetch(f"https://fred.stlouisfed.org/graph/fredgraph.csv?id={fid}", os.path.join(OUT, fid + ".csv"))
    for name, sid in (("usdt", 1), ("usdc", 2)):
        have[name] = fetch(f"https://stablecoins.llama.fi/stablecoincharts/all?stablecoin={sid}", os.path.join(OUT, name + ".json"))
    dash = json.load(open(DASH))
    dates = pd.to_datetime(dash["series"]["date"])
    out = {}
    for fid, key in FRED.items():
        if not have.get(fid):
            continue
        s = fred_series(fid)
        out[key] = on_dates(s, dates)
    if have.get("usdt") and have.get("usdc"):
        out["macro_stable_supply"] = (llama_series("usdt") + llama_series("usdc")).reindex(dates)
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
        json.dump(dash, open(DASH, "w"))
    try:
        declare_writes(OUT, DASH)
    except (Exception, SystemExit) as exc:  # the files are written; a guard problem is reported, not a dead run
        FAILED.append(f"data_guard: {exc}")
    last = {k: (v.dropna().index[-1].date().isoformat(), float(v.dropna().iloc[-1])) if v.notna().any() else None
            for k, v in out.items()}
    print(json.dumps({"written": list(series), "last": last, "failed_sources": FAILED, "stale_files_used": [f for f in FAILED]}, default=str))
    # last, and first in recover's record: which sources failed and why, in a line the record never cuts
    names = sorted({f.split(":", 1)[0] for f in FAILED})
    print(f"SUMMARY macro_pull failed={','.join(names) or 'none'}" + (f" first={FAILED[0][:160]}" if FAILED else ""))
    if FAILED:
        sys.exit(2)  # partial: the health line shows which source failed; files on disk are the previous day's


if __name__ == "__main__":
    main()
