"""Backfill high and low into panel_xs from Binance daily klines.

The panel was built with close only. The range measures need high and low, and
Binance klines carry both in the same response. One name per cycle, resumable,
filling the two columns where they are blank in the existing file. A value
already in the file is never replaced, every write goes through a synced temp
file, and each written file is declared to data_guard.
"""

import json
import os
import sys
from datetime import datetime, timezone
from urllib.parse import quote

# procmgr restarts from a clean environment, which does not have the user
# site on its path. The libraries live there, so the script adds them itself.
_SITE = "/opt/data/.local/lib/python3.14/site-packages"
if _SITE not in sys.path:
    sys.path.insert(0, _SITE)

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import pandas as pd
import data_guard
import rate_budget

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PANEL = os.path.join(ROOT, "data", "panel_xs")
PROGRESS = os.path.join(ROOT, "ops", "high_low_progress.json")
DEFERRED = os.path.join(ROOT, "ops", "high_low_deferred.json")


# One kline call returns the newest 1500 daily bars. A panel that starts
# before that window needs the earlier pages, or high and low exist only on
# the last few days and a range measure still has nothing to score.
PAGE = 1500


def column_complete(path):
    """True when high and low are present on every row that has a close.

    A header with a handful of recent values is the one-page write. That
    file stays pending, so a progress mark cannot hide a short column. A file
    pandas cannot read is not complete either, so it is deferred, not retried
    at the front of the queue every cycle.
    """
    try:
        frame = pd.read_csv(path)
    except ValueError:
        return False
    if "high" not in frame.columns or "low" not in frame.columns:
        return False
    if "close" not in frame.columns or frame.empty:
        return False
    have_close = frame["close"].notna()
    return bool(have_close.any()) and bool(
        frame.loc[have_close, "high"].notna().all()
        and frame.loc[have_close, "low"].notna().all())


def _load(path, default):
    """The JSON in path, or default when it is missing or damaged.

    The old writer neither closed nor synced these files, and the 2026-11-29 full
    disk truncated files written that way. A damaged one failed every cycle; read
    as empty, the walk goes on and the next save replaces it.
    """
    try:
        with open(path) as handle:
            value = json.load(handle)
    except FileNotFoundError:
        return default
    except ValueError as exc:
        print(f"{path} unreadable ({type(exc).__name__}), read as empty", flush=True)
        return default
    return value if isinstance(value, type(default)) else default


def _save(path, value):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    data_guard.write_atomic(path, lambda handle: json.dump(value, handle))


def pending():
    done = set(_load(PROGRESS, []))
    waiting = []
    for name in sorted(os.listdir(PANEL)):
        if not (name.startswith("binance_") and name.endswith(".csv")):
            continue
        path = os.path.join(PANEL, name)
        if name in done and column_complete(path):
            continue
        waiting.append(name)
    # A name that just failed sits at the back, so the next cycle takes a
    # different one. Without this, one 400 is the only name the walk ever sees.
    order = _load(DEFERRED, [])
    front = [name for name in waiting if name not in order]
    back = [name for name in order if name in waiting]
    return front + back


def defer(name):
    """Move a failing name to the back of the queue, remembered across cycles."""
    order = [item for item in _load(DEFERRED, []) if item != name]
    order.append(name)
    _save(DEFERRED, order)
    return order


def klines(symbol, getter):
    """Every daily bar, walking back a page at a time from the newest window."""
    bars = {}
    end = None
    for _page in range(20):
        url = ("https://fapi.binance.com/fapi/v1/klines?symbol="
               + quote(symbol, safe="") + f"&interval=1d&limit={PAGE}")
        if end is not None:
            url += f"&endTime={end - 1}"
        got = json.loads(getter(url, timeout=30))
        if not isinstance(got, list) or not got:
            break
        for row in got:
            bars[datetime.fromtimestamp(row[0] / 1000, timezone.utc).strftime("%Y-%m-%d")] = (
                float(row[2]), float(row[3]))
        oldest = min(row[0] for row in got)
        if len(got) < PAGE or end == oldest:
            break
        end = oldest
    return bars


def fill_missing(frame, bars):
    """Fill high and low only where they are blank. Returns the frame and the rows filled.

    The old write set both columns from the response on every date, so an empty or
    shorter answer (a settling or delisted contract) blanked values already in the
    file, and the health check saw the file shrink. A date the response lacks keeps
    what it had, and a value already present is never replaced.
    """
    out = frame.copy()
    days = out["date"].astype(str).str.slice(0, 10)
    filled = pd.Series(False, index=out.index)
    for column, at in (("high", 0), ("low", 1)):
        fetched = days.map({day: pair[at] for day, pair in bars.items()})
        if column not in out.columns:
            out[column] = fetched
            take = fetched.notna()
        else:
            take = out[column].isna() & fetched.notna()
            out.loc[take, column] = fetched[take]
        filled |= take
    return out, int(filled.sum())


def backfill(name, getter=None):
    symbol = name.replace("binance_", "").replace(".csv", "")
    getter = getter or (lambda url, timeout=30: rate_budget.get(url, timeout=timeout))
    try:
        bars = klines(symbol, getter)
    except Exception as exc:  # noqa: BLE001
        print(f"skip {symbol}: {exc}", flush=True)
        return 0
    if not bars:
        print(f"skip {symbol}: empty klines response, file left as it was", flush=True)
        return 0
    path = os.path.join(PANEL, name)
    try:
        frame = pd.read_csv(path, float_precision="round_trip")
    except ValueError as exc:
        print(f"skip {symbol}: file unreadable, not rewritten: {exc}", flush=True)
        return 0
    if frame.empty or "date" not in frame.columns:
        return 0
    frame, filled = fill_missing(frame, bars)
    if not filled:
        return 0
    data_guard.write_atomic(path, lambda handle: frame.to_csv(handle, index=False))
    data_guard.declare("data/panel_xs", [name], "high_low: missing high/low filled from Binance klines")
    return filled


def cycle(ctx):
    """One name a cycle, with what it did and the queue length in status_line.

    run_loop keeps every other key at its first cycle's value in the heartbeat,
    so 'remaining' read there is stale.
    """
    out = _cycle()
    out["status_line"] = (f"{out['name']}: {out['filled']} rows filled"
                          + (", incomplete, deferred" if out.get("deferred") else "") + "; "
                          if "name" in out else "") + f"{out['remaining']} names pending"
    return out


def _cycle():
    left = pending()
    if not left:
        return {"remaining": 0}
    name = left[0]
    try:
        filled = backfill(name)
    except Exception:
        # A column pandas will not fill (text in high, say) or a refused declaration
        # raises after the fetch. Left at the front, the name would have its pages
        # fetched again every cycle and the walk would never move on.
        defer(name)
        raise
    path = os.path.join(PANEL, name)
    if not column_complete(path):
        # A 400, an empty body, or a short write is this name, not the queue.
        # Leave it pending and take a different name next cycle.
        defer(name)
        return {"name": name, "filled": filled, "incomplete": 1,
                "deferred": 1, "remaining": len(left)}
    done = set(_load(PROGRESS, []))
    done.add(name)
    _save(PROGRESS, sorted(done))
    return {"name": name, "filled": filled, "remaining": len(left) - 1}


if __name__ == "__main__":
    from daemon_base import run_loop
    run_loop("high_low", interval_sec=120, cycle=cycle, align=False)
