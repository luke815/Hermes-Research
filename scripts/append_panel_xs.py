"""Append yesterday's bar to every live Binance name in the point-in-time panel.

The daily refresh owns the daily panel. This owns the newest rows of
data/panel_xs. It is the panel_append daemon: each cycle reads the last rows of
every live name's file and makes one kline call, through the shared budget,
only for the files that do not have yesterday yet. That call asks for every
closed day after the file's newest date, so a file left behind while the daemon
was down gets the days it missed instead of a hole before yesterday's row. Each
bar is stored under the date it opened on, never another. It declares to
data_guard exactly the files it wrote. A name is asked at most TRIES times a
day; one that still has no bar is logged by name as a gap and nothing is
invented for it (the next day's call asks for that day again). Once
every live name has yesterday's row or is a gap, the day is done and a cycle
reads the tails and makes no call, unless a row has gone missing since.
BREAK_AFTER fetch errors in a row end the cycle, so a vendor that is down or
refusing gets a few requests every 15 minutes, not one per name.

It used to be a one-shot script registered as a daemon. The supervisor
relaunched it within a minute of every exit, so it fetched and rewrote every
file all day long and took the whole shared budget.

Usage: python3 scripts/append_panel_xs.py   (procmgr runs it as panel_append)
"""

import json
import os
import re
from datetime import date, datetime, timezone, timedelta
import sys
from urllib.parse import quote

# procmgr restarts from a clean environment, which does not have the user
# site on its path. The libraries live there, so the script adds them itself.
_SITE = "/opt/data/.local/lib/python3.14/site-packages"
if _SITE not in sys.path:
    sys.path.insert(0, _SITE)

import pandas as pd

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import data_guard
import rate_budget
from rate_budget import BudgetStop

PANEL = os.path.join(ROOT, "data", "panel_xs")
UNIVERSE = os.path.join(ROOT, "data", "universe.csv")
STATE = os.path.join(ROOT, "ops", "panel_append_state.json")
TRIES = 3  # fetches per name per day before the name is reported as a gap for that day
BREAK_AFTER = 3  # fetch errors in a row that end the cycle: the vendor is refusing, not one name
DECLARE_EVERY = 20  # declare in batches, so a kill mid-cycle leaves at most this many undeclared
PAGE = 1500  # the most daily bars one kline call returns
DAY_MS = 86_400_000
DATE = re.compile(r"\d{4}-\d{2}-\d{2}$")


def live_names():
    """Live Binance symbols, each once, in file order: a name listed twice in data/universe.csv is one name."""
    universe = pd.read_csv(UNIVERSE)
    listed = universe[(universe.exchange == "binance") & (universe.delisted == 0)]
    return list(dict.fromkeys(listed.symbol))


def path_for(symbol):
    return os.path.join(PANEL, f"binance_{symbol}.csv")


def tail_dates(path):
    """The dates on the file's last rows. Reads the header and the last 4 KB only.

    Files are sorted by date, so yesterday, the newest closed day, is in the tail
    when it is anywhere. A missing file, or one with no date column, has none.
    """
    try:
        with open(path, "rb") as handle:
            header = handle.readline().decode("utf-8", "replace").strip().split(",")
            handle.seek(0, os.SEEK_END)
            handle.seek(max(0, handle.tell() - 4096))
            tail = handle.read().decode("utf-8", "replace").splitlines()
    except FileNotFoundError:
        return []
    if "date" not in header:
        return []
    at = header.index("date")
    dates = []
    for line in tail[1:] or tail:  # the first line of the tail may be cut
        fields = line.split(",")
        if len(fields) > at and DATE.match(fields[at][:10]):
            dates.append(fields[at][:10])
    return dates


def first_missing(dates, day):
    """The first day to ask for: the day after the file's newest date before day, else day.

    Asking only for yesterday after the daemon was down (the supervisor had
    nothing to restart for nine days from 2026-11-29) left a hole before
    yesterday's row that nothing reported or filled. A file with no dates is a
    name listed_pull has not pulled yet: it gets day only, not a history.
    """
    before = [d for d in dates if d < day]
    if not before:
        return day
    return (date.fromisoformat(max(before)) + timedelta(days=1)).isoformat()


def _ms(day):
    return int(datetime.fromisoformat(day).replace(tzinfo=timezone.utc).timestamp() * 1000)


def fetch_bars(symbol, first, day, getter):
    """The closed daily bars from first through day, each under the date it opened on. One call.

    Binance answers a startTime with the first bar at or after it. For a name
    listed after day that is a later bar, and the old code stored it under day.
    A bar is kept only when it opens on a UTC midnight from first through day,
    so a bar is never filed under another date and today's open bar never lands.
    endTime is day's last millisecond, so day's bar is inside it whether the
    vendor bounds by open time or by close time.
    """
    start, end = _ms(first), _ms(day)
    limit = max(1, min(PAGE, (end - start) // DAY_MS + 1))
    url = ("https://fapi.binance.com/fapi/v1/klines?symbol=" + quote(symbol, safe="")
           + f"&interval=1d&startTime={start}&endTime={end + DAY_MS - 1}&limit={limit}")
    got = json.loads(getter(url, timeout=30))
    if not isinstance(got, list):
        return []
    rows = {}
    for bar in got:
        opened = int(bar[0])
        if opened % DAY_MS or not start <= opened <= end:
            continue
        stamp = datetime.fromtimestamp(opened / 1000, timezone.utc).strftime("%Y-%m-%d")
        rows[stamp] = {"date": stamp, "close": float(bar[4]), "high": float(bar[2]), "low": float(bar[3]),
                       "volume_base": float(bar[5]), "volume_usd": float(bar[7])}
    return [rows[stamp] for stamp in sorted(rows)]


def write_rows(path, rows):
    """Add the rows whose dates the file lacks, through a synced temp file. Returns the rows added.

    Rows already in the file are kept as read and never replaced: the dates asked
    for come after the file's newest one, and no writer stores a bar before its
    day has closed. A file with rows but no date column raises ValueError and is
    left alone; sorting it by a date it does not have would keep one row of it.
    """
    from regime_tester.panel_integrity import clean_frame
    frame = pd.DataFrame()
    if os.path.exists(path) and os.path.getsize(path) > 0:
        frame = pd.read_csv(path, float_precision="round_trip")
    if len(frame) and "date" not in frame.columns:
        raise ValueError(f"no date column in {os.path.basename(path)}")
    have = set(frame["date"].astype(str).str.slice(0, 10)) if "date" in frame.columns else set()
    added = [row for row in rows if row["date"] not in have]
    if not added:
        return []
    frame = clean_frame(pd.concat([frame, pd.DataFrame(added)], ignore_index=True), today="9999-12-31")
    data_guard.write_atomic(path, lambda handle: frame.to_csv(handle, index=False))
    return added


def declare_appended(names):
    """Tell the guard which files this run wrote, by name.

    A count is not a list of names. Passing one makes the guard iterate the
    digits, the job exits with an error, and the supervisor restarts it. Only
    the files written are named: declaring every live name refreshed the
    manifest entry of files this run never touched, which hid any shrink or
    rewrite another writer had made.
    """
    if not names:
        return None
    return data_guard.declare(
        "data/panel_xs", [f"binance_{symbol}.csv" for symbol in names],
        "append_panel_xs: yesterday's bar")


def _load_state():
    try:
        with open(STATE) as handle:
            state = json.load(handle)
        return state if isinstance(state, dict) else {}
    except (OSError, ValueError):
        return {}  # no state or a damaged one: the tails are the truth, so the day is re-checked


def _save_state(state):
    os.makedirs(os.path.dirname(STATE), exist_ok=True)
    data_guard.write_atomic(STATE, lambda handle: json.dump(state, handle, indent=1))


def cycle(ctx, getter=None, today=None):
    """Append yesterday's row, and any closed day before it the file lacks, to the live files without it.

    The tails are read every cycle, also once the day is done: a file that lost
    the row after it was written (another writer replacing the file from an
    older read) gets it back, within the day's TRIES. A done day with nothing
    missing makes no call.
    """
    getter = getter or (lambda url, timeout=30: rate_budget.get(url, timeout=timeout))
    today = today or datetime.now(timezone.utc).date()
    day = (today - timedelta(days=1)).isoformat()
    state = _load_state()
    tries = state.get("tries", {}) if state.get("day") == day else {}
    asked_before = dict(tries)
    tails = {s: tail_dates(path_for(s)) for s in live_names()}
    missing = [s for s, dates in tails.items() if day not in dates]
    # Least-asked first, so errors while the vendor is down are spread over the
    # names instead of using up the same few names' tries.
    todo = sorted((s for s in missing if tries.get(s, 0) < TRIES), key=lambda s: tries.get(s, 0))
    written, pending, have_day, calls, failed, no_bar, earlier, stopped, in_row = [], [], set(), 0, 0, 0, 0, None, 0
    try:
        for symbol in todo:
            calls += 1
            try:
                rows = fetch_bars(symbol, first_missing(tails[symbol], day), day, getter)
            except BudgetStop as exc:
                stopped = str(exc)[:120]
                break  # the vendor said stop twice; the rest wait for the next cycle
            except Exception as exc:  # noqa: BLE001
                print(f"skip {symbol}: {exc}", flush=True)
                tries[symbol] = tries.get(symbol, 0) + 1
                failed += 1
                in_row += 1
                if in_row >= BREAK_AFTER:
                    # A timeout, a 5xx or an IP ban fails every name alike. Asking the
                    # rest now would only extend a ban; the next cycle tries again.
                    stopped = f"{in_row} fetch errors in a row, last: {exc}"[:120]
                    break
                continue
            in_row = 0
            try:
                added = write_rows(path_for(symbol), rows) if rows else []
            except ValueError as exc:  # a file pandas cannot parse is left as it is, and counted
                print(f"skip {symbol}: file unreadable, not rewritten: {exc}", flush=True)
                tries[symbol] = tries.get(symbol, 0) + 1
                failed += 1
                continue
            if added:
                written.append(symbol)
                pending.append(symbol)
                before = [row["date"] for row in added if row["date"] != day]
                if before:
                    earlier += len(before)
                    print(f"{symbol}: {len(before)} closed days the file lacked before {day} added, "
                          f"{before[0]} to {before[-1]}", flush=True)
                if len(pending) >= DECLARE_EVERY:
                    batch, pending = pending, []  # a refused batch is not declared a second time below
                    declare_appended(batch)
            if any(row["date"] == day for row in added):
                have_day.add(symbol)
            else:
                # No bar for the day (not listed yet, settling, delisted): asked again
                # next cycle until TRIES, then logged as a gap. Nothing is filled in.
                tries[symbol] = tries.get(symbol, 0) + 1
                no_bar += 1
    finally:
        # The state is saved even when a write or a declaration fails, so the tries count.
        left = [s for s in missing if s not in have_day]
        gaps = sorted(s for s in left if tries.get(s, 0) >= TRIES)
        done = stopped is None and len(gaps) == len(left)
        _save_state({"day": day, "done": done, "tries": tries, "gaps": gaps,
                     "at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")})
        declare_appended(pending)
    given_up = [s for s in gaps if asked_before.get(s, 0) < TRIES]
    if given_up:
        # By name, so a gap is on record as a gap; the state file keeps only today's.
        print(f"{day}: no bar after {TRIES} tries, left as a gap: {' '.join(given_up[:40])}"
              + (f" and {len(given_up) - 40} more" if len(given_up) > 40 else ""), flush=True)
    line = (f"{day} {'done' if done else 'open'}: appended {len(have_day)}, {len(left)} still without it "
            f"({len(gaps)} given up), {earlier} earlier days filled, {no_bar} no bar, {failed} errors"
            + (f", stopped: {stopped[:80]}" if stopped else ""))
    return {"calls": calls, "status_line": line, "day": day, "done": done, "appended": len(have_day),
            "files_written": len(written), "earlier_days": earlier, "missing": len(left),
            "no_bar": no_bar, "failed": failed, "gaps": len(gaps)}


def heartbeat_cycle(ctx):
    """cycle() as run_loop sees it: the call count and the status line only.

    run_loop refreshes only as_of, calls, pushed and status_line after the first
    cycle; any other key keeps the first cycle's value. A day or done flag in
    the heartbeat would read as current weeks later, so the day's counts travel
    in status_line, which run_loop also writes to the log.
    """
    out = cycle(ctx)
    return {"calls": out["calls"], "status_line": out["status_line"]}


if __name__ == "__main__":
    from daemon_base import run_loop
    # Every 15 minutes, first at 00:02 UTC. A done day costs a read of each file's last 4 KB.
    run_loop("panel_append", interval_sec=900, cycle=heartbeat_cycle, align=True, offset_sec=120,
             max_cycle_sec=3600)
