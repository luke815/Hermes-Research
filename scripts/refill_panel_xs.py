"""Refill the interior holes of data/panel_xs: closed days missing between a live file's first and last rows.

One-off (backlog N0e). append_panel_xs asks only for the days after each file's newest row. The panel_append
daemon was down from 2026-11-29 to 2026-12-08, and the rows written after it came back sit after that hole, so
nothing asks for those days again: alt_ls_board's 7-day reading is null on every name and its history stops at
the hole (audit 2026-12-11, item 13).

For every live Binance name (data/universe.csv, the list append_panel_xs reads), this reads the file's dates,
finds each run of calendar days missing between its first and last date (inside --since/--until when given) and
asks for each run with one append_panel_xs.fetch_bars call through the shared budget. The bars go in through
append_panel_xs.write_rows: only dates the file lacks, each under the UTC day it opened on, the rows already in
the file kept as read. A kline carries no funding or open interest, so funding_rate and oi_usd stay empty on the
added rows; nothing is filled in. A run the vendor has no bar for is reported by name and left as a hole. The
files written are declared to data_guard by name, in batches, as append_panel_xs does. BREAK_AFTER fetch errors
in a row, or the budget saying stop, end the run; running it again asks only for what is still missing. Every
no-bar, partial and failed run is named in the summary; only the dry-run's list of holes is cut at SHOW.

Usage: sh scripts/py scripts/refill_panel_xs.py [--since YYYY-MM-DD] [--until YYYY-MM-DD] [--dry-run]
  --dry-run   list the holes and make no call; writes nothing
Prints one JSON summary and, unless --dry-run, records it through write_result as
results/<date>_refill_panel_xs.json. Exit 0 when every hole was asked for (filled, or no bar from the vendor);
75 when the run stopped early or a call for a hole failed (run it again: those holes are asked for again); 3 when
the summary could not be recorded (the panel files are written and declared either way).
"""

import argparse
import json
import os
import sys
from datetime import date, timedelta

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import append_panel_xs as ap  # noqa: E402  (also puts the box's user site on the path, for pandas)
import data_guard  # noqa: E402
import rate_budget  # noqa: E402

import pandas as pd  # noqa: E402

REASON = "refill_panel_xs: interior days missing behind newer rows (N0e)"
SHOW = 40  # holes listed by name in the dry-run summary; the counts cover all of them


def file_dates(path):
    """Every date in the file, or None when it has no date column (such a file is left alone)."""
    frame = pd.read_csv(path, usecols=lambda c: c == "date", dtype=str)
    if "date" not in frame.columns:
        return None
    return {d[:10] for d in frame["date"].dropna() if ap.DATE.match(d[:10])}


def holes(dates, since=None, until=None):
    """The runs (first, last) of calendar days missing between the first and the last date, inside since..until."""
    if not dates:
        return []
    lo, hi = min(dates), max(dates)
    start = date.fromisoformat(max(lo, since) if since else lo)
    end = date.fromisoformat(min(hi, until) if until else hi)
    runs, first, day = [], None, start
    while day <= end:
        stamp = day.isoformat()
        if stamp not in dates:
            first = first or stamp
        elif first:
            runs.append((first, (day - timedelta(days=1)).isoformat()))
            first = None
        day += timedelta(days=1)
    if first:
        runs.append((first, end.isoformat()))
    return runs


def pieces(first, last):
    """A run split into spans of at most ap.PAGE days, the most one kline call returns."""
    out, start, end = [], date.fromisoformat(first), date.fromisoformat(last)
    while start <= end:
        stop = min(end, start + timedelta(days=ap.PAGE - 1))
        out.append((start.isoformat(), stop.isoformat()))
        start = stop + timedelta(days=1)
    return out


def declare(names):
    """data_guard.declare for the files written, by name; a refusal raises, as in append_panel_xs."""
    if not names:
        return None
    return data_guard.declare("data/panel_xs", [os.path.basename(ap.path_for(s)) for s in names], REASON)


def refill(getter=None, since=None, until=None, dry_run=False):
    """Fill every live file's interior holes. Returns the summary."""
    getter = getter or (lambda url, timeout=30: rate_budget.get(url, timeout=timeout))
    names = ap.live_names()
    todo, unreadable = [], []
    for symbol in names:
        path = ap.path_for(symbol)
        if not os.path.exists(path):
            continue
        try:
            dates = file_dates(path)
        except ValueError as exc:  # pandas' parser and empty-file errors are ValueErrors
            dates, why = None, f"{type(exc).__name__}: {exc}"[:80]
        else:
            why = "no date column"
        if dates is None:
            unreadable.append(f"{symbol}: {why}")
            continue
        todo += [(symbol, first, last) for first, last in holes(dates, since, until)]
    missing = sum((date.fromisoformat(b) - date.fromisoformat(a)).days + 1 for _, a, b in todo)
    summary = {"since": since, "until": until, "dry_run": dry_run, "live_names": len(names),
               "files_with_holes": len({s for s, _, _ in todo}), "holes": len(todo), "days_missing": missing,
               "first_holes": [f"{s} {a}..{b}" for s, a, b in todo[:SHOW]], "unreadable": unreadable}
    if dry_run:
        return summary
    calls, added_days, failed, in_row, stopped = 0, 0, 0, 0, None
    written, pending, no_bar, partial, failed_runs = [], [], [], [], []
    try:
        for symbol, first, last in todo:
            got, error = [], None
            for a, b in pieces(first, last):
                calls += 1
                try:
                    got += ap.fetch_bars(symbol, a, b, getter)
                except ap.BudgetStop as exc:
                    stopped = str(exc)[:120]  # the vendor or the budget said stop; a second run asks for what is left
                    break
                except Exception as exc:  # noqa: BLE001
                    error = exc
                    break
            if stopped:
                break
            if error is not None:
                print(f"skip {symbol} {first}..{last}: {error}", flush=True)
                failed += 1
                failed_runs.append(f"{symbol} {first}..{last}: {error}"[:160])
                in_row += 1
                if in_row >= ap.BREAK_AFTER:
                    # a timeout, a 5xx or an IP ban fails every name alike; asking the rest would extend a ban
                    stopped = f"{in_row} fetch errors in a row, last: {error}"[:120]
                    break
                continue
            in_row = 0
            try:
                added = ap.write_rows(ap.path_for(symbol), got) if got else []
            except ValueError as exc:  # a file pandas cannot parse is left as it is
                unreadable.append(f"{symbol}: {exc}"[:120])
                continue
            if not added:
                no_bar.append(f"{symbol} {first}..{last}")
                continue
            asked = (date.fromisoformat(last) - date.fromisoformat(first)).days + 1
            if len(added) < asked:  # the vendor has some of the run's days: the rest stay a hole, named here
                partial.append(f"{symbol} {first}..{last}: {asked - len(added)} of {asked} days no bar")
            added_days += len(added)
            if symbol not in written:
                written.append(symbol)
                pending.append(symbol)
            if len(pending) >= ap.DECLARE_EVERY:
                batch, pending = pending, []
                declare(batch)
    finally:
        declare(pending)
    summary.update({"calls": calls, "days_added": added_days, "files_written": len(written),
                    "no_bar_runs": len(no_bar), "no_bar": no_bar, "partial_runs": len(partial),
                    "partial": partial, "failed": failed, "failed_runs": failed_runs, "stopped": stopped})
    return summary


def record(summary):
    """The summary through write_result. Returns (path, None) or (None, reason)."""
    try:
        from regime_tester.results_io import write_result
        return write_result("refill_panel_xs", summary, inputs=["data/panel_xs", "data/universe.csv"]), None
    except Exception as exc:  # noqa: BLE001 - the panel files are written and declared; only the record is missing
        return None, f"{type(exc).__name__}: {exc}"[:200]


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--since", help="first day to refill, YYYY-MM-DD (default: each file's first row)")
    parser.add_argument("--until", help="last day to refill, YYYY-MM-DD (default: each file's last row)")
    parser.add_argument("--dry-run", action="store_true", help="list the holes; no call, no write")
    args = parser.parse_args(argv)
    for value in (args.since, args.until):
        if value:
            date.fromisoformat(value)  # a malformed date stops here, before any call
    summary = refill(since=args.since, until=args.until, dry_run=args.dry_run)
    if args.dry_run:
        print(json.dumps(summary))
        return 0
    path, reason = record(summary)
    print(json.dumps({**summary, "result": os.path.relpath(path, ROOT) if path else None, "unstamped_reason": reason}))
    if summary["stopped"]:
        print(f"STOPPED refill_panel_xs: {summary['stopped']}; run it again for what is left")
        return 75
    if summary.get("failed"):
        # a hole whose call failed is neither filled nor a no-bar run: exit 0 would read as done
        print(f"FAILED refill_panel_xs: {summary['failed']} holes' calls failed (failed_runs); run it again for them")
        return 75
    if reason:
        print(f"UNSTAMPED refill_panel_xs: {reason}")
        return 3
    return 0


if __name__ == "__main__":
    sys.exit(main())
