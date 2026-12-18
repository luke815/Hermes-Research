"""The long/short book on the page through the day: dashboard/keys/ls_live.json, and with --push the same bytes as
ls_live.json at the root of the dashboard repository, the only file its commit changes.

Why (2026-12-17): the owner asked why the page did not show how the week's long and short baskets were going, and why
the names did not update. The page showed the board (dashboard/keys/ls_board.json), which recover.py builds once a day
and pushes inside data.json, and nothing of the open week's baskets at all. scripts/intraday_alerts.py computed each
name's move since entry every 15 minutes for Telegram only. This writes the same reading for the page, every hour.

Inputs, all files already on the box (no vendor call):
  week     results/ls_ledger.csv as intraday_alerts reads it (read_ledger, pick_weeks): week W is a Monday, entered at
           the close of the data/panel_xs row dated W+1 (that bar closes at W+2 00:00 UTC) and held to the close of row
           W+8. Rows in alt_ls_board.LATE are shown as not positions. A row listed after its entry close is a position
           and says so (listed_late).
  entry    each name's close on row W+1 in data/panel_xs (intraday_alerts.entry_close), and BTC's the same way. A name
           the paper desk holds that has no such close takes the price the desk booked its entry at, as the Telegram
           alerts take it (intraday_alerts.book), so the two count the same names; and where the alerts took another
           entry for the name this week (they take it once a week: a close that came or changed later), theirs, from
           ops/alerts_state.json, so the two count the same moves.
  desk     the paper desk (scripts/desk_run.py) and the same list: results/desk_targets/<W>.json, the list it froze, and
           dashboard/keys/desk.json's alerts block, read as intraday_alerts reads it (read_desk, paper_book: not at all
           when over desk_max_age_days old or with desk_lines off), for the price it booked each coin's entry at.
           ops/desk.json and dashboard/keys/ls2.json say whether the desk takes the board's list (rule ALT_LS), and so
           runs the board for it each hour at :50 on a Tuesday until it is written.
  list     what the board's first write of a Monday's list waits for (alt_ls_board.not_listed_yet, LEDGER-WAIT):
           ops/panel_append_state.json done with that Monday, and ls_core.READY_SHARE of the names that had funding in
           the six days before having that Monday's, counted from the funding dates below; from ls_core.MAKE_DO_HOUR UTC
           on the Tuesday neither is waited for. At any hour, that Monday's bars: the board ranks the panel's last
           Monday, so without that Monday's row for BTC and the names (the last row of each file below) no run writes
           it; and the paper desk runs the board only once the bars are whole (until panel_append is done, every name).
  prices   data/intraday/marks.json, every USDT perpetual's Binance mark, written by the live daemon every 5 minutes;
           without it the top-100 5-minute store (intraday_alerts.read_marks). Marks older than marks_max_age_min
           (ops/alerts.json, 20) are still shown, with their time, and the key says stale. A mark more than
           mark_sanity_ratio (5) times off both the entry and the last mark the Telegram alerts took for the name this
           week (ops/alerts_state.json, box-local) is another contract, not a move: intraday_alerts.book's own test, so
           a squeeze that builds over the week stays in the averages here as it does in Telegram.
  board    dashboard/keys/ls_board.json: its as_of and file time, its own funding check at the build, the names of its
           universe (universe_names), and the history test of the rule (history.periods).
  funding  for each name of the board's universe, and BTC, the last row and the last funding_rate cell of the
           data/panel_xs file the board reads for it (alt_ls_board.load_xs: the first with a year of closes), read from
           the end of the file (a few KB a name; a name with more than one file has them counted first).

What it says (percent only, never a size: the dashboard repository is public):
  - per name: entry close, live price, the price move since entry, the side's result (a long's is the move, a short's is
    the move with the sign turned: a short gains when its price falls), and the move against BTC's over the same time
  - per side: the equal-weight average of the priced names, as the ledger's rule weighs them; the spread is the long
    average move minus the short average move, which is the long result plus the short result
  - BTC's move from its close at the same entry row
  - the names without a price, and why
  - the funding behind the board: how many of its names have a reading at most FUND_MAX_AGE_DAYS before the panel's
    newest close (the as_of the next board build will use), the newest and oldest reading, and what the board itself
    saw at its build
  - when the next list is written and entered: before its entry close a list not written yet waits (what for, and by
    which run it is written at the latest; no run while Monday's bars are not on the panel); late only once that close
    has passed without it, as the desk's DESK-LATE and missed week have it: the next daily refresh once Monday's bars
    are on file writes it then, a position from that close, listed late
  - what the paper desk holds of the list (paper): the list it froze, the names it left out and why, and the price it
    booked each entry at. Which wins where they could differ:
      names   the board's ledger, for the baskets here and in Telegram; the desk's frozen file for the paper book. The
              desk freezes the ledger's rows as first written and neither is rewritten, so the two are one list less
              the names the desk cannot trade (each named with its reason). A frozen file whose names differ from the
              ledger's (a ledger put back and written again after the freeze) is a problem here; the ledger's stand.
      entry   the same close, the Tuesday's (row W+1). Its price: data/panel_xs's close for the figures here and in
              Telegram (the entry Telegram took, where that differs), as the board fills its week from it; the desk's
              booked price for the paper book (paper.entry), which stands when the panel changes later. A panel close
              more than regime_tester.desk.PRICE_GAP off the booked one is a problem here.
      a list written after its entry close is a position from that close here and in Telegram (listed late); the paper
              desk holds nothing that week (missed).
  - the history test: this rule failed it (alt_ls_board's history, judged by research/outside/ALT_LS_PREREG.md's pass
    rule)
  A name's figures are rounded to 0.1 as intraday_alerts.pct rounds them, so the page and Telegram give the same
  number for the same mark; the side averages and the spread to 0.01, the spread as the sum of the two side results.

--push (the scheduler, every hour at :10): under the same two locks as the GitHub inbox's fetch and push (inbox_lib.
git_lock: ops/locks/inbox_git.lock around recover.lock), so recover.py and the scheduler wait it out for up to a minute
and a recover at work makes this run skip its slot (exit 75: the recover writes this key into data.json and pushes
it). origin/main of the dashboard checkout is fetched, a commit that changes only ls_live.json is built on its tip in
an index of its own (the checkout's branch, index and files are not used), and pushed; a push refused because main
moved is built again on the new tip. Nothing is pushed when GitHub's ls_live.json says the same apart from its
generated_at. The token reaches git through its environment (recover.git), never argv or a URL, and every printed line
is redacted. Afterwards the box's checkout is moved forward to the pushed commit when that is all it lacks, so the
research job does not read the box as behind; anything else is left to recover.py.

Usage: sh scripts/py scripts/ls_live.py [--push] [--dry-run]
  (none)     write dashboard/keys/ls_live.json (recover.py's daily refresh, after the desk and before the assembler)
  --push     write it and put it on GitHub as ls_live.json
  --dry-run  print the key; write and push nothing
Last line: SUMMARY ls_live ... Exit 0: written (and pushed or unchanged on GitHub). 75: written; the push was skipped
because a recover holds the lock. 2: written; the push failed (GitHub unreachable or refusing): the line says why.
1: the key could not be built or written. ops/ls_live_last.json (box-local) keeps the last run's outcome.
"""

from __future__ import annotations

import argparse
import csv
import json
import math
import os
import subprocess
import sys
import time
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "scripts"))

import intraday_alerts as ia  # noqa: E402  read_ledger, pick_weeks, week_times, entry_close, read_marks: one reading
from alt_ls_board import FUND_MAX_AGE_DAYS, LATE  # noqa: E402
from regime_tester.desk import ALT_LS, PRICE_GAP  # noqa: E402
from regime_tester.ls_core import MAKE_DO_HOUR, READY_SHARE  # noqa: E402  the board's LEDGER-WAIT bounds
from regime_tester.results_io import payload_sha256  # noqa: E402

PATHS = {
    "ledger": os.path.join(ROOT, "results", "ls_ledger.csv"),
    "targets": os.path.join(ROOT, "results", "desk_targets"),  # the paper desk's frozen weeks
    "desk": os.path.join(ROOT, "dashboard", "keys", "desk.json"),
    "desk_config": os.path.join(ROOT, "ops", "desk.json"),
    "ls2": os.path.join(ROOT, "dashboard", "keys", "ls2.json"),
    "append_state": os.path.join(ROOT, "ops", "panel_append_state.json"),
    "panel_xs": os.path.join(ROOT, "data", "panel_xs"),
    "marks": os.path.join(ROOT, "data", "intraday", "marks.json"),
    "store": os.path.join(ROOT, "data", "intraday", "5m"),
    "config": os.path.join(ROOT, "ops", "alerts.json"),
    "alerts_state": os.path.join(ROOT, "ops", "alerts_state.json"),  # the alerts' last accepted mark of each name
    "board": os.path.join(ROOT, "dashboard", "keys", "ls_board.json"),
    "key": os.path.join(ROOT, "dashboard", "keys", "ls_live.json"),
    "last": os.path.join(ROOT, "ops", "ls_live_last.json"),
    "dash": os.path.join(ROOT, "dashboard"),
}
SCHEMA = 1
PUBLISHED = "ls_live.json"  # the dashboard repository's root file the page fetches
TRACKING = "refs/remotes/origin/main"
LOCK_WAIT = 60  # seconds to wait for recover.lock: the inbox holds it 40 s at most; a recover holds it for many minutes
TRIES = 3  # pushes in one hold; each refused one is built again on the tip GitHub moved to
DAILY_REFRESH = "06:35"  # UTC, ops/cron/regime-daily-refresh.md: recover --refresh, which rebuilds the board
DESK_MINUTE = 50  # scripts/scheduler.py's desk slot: on a Tuesday the desk runs the board for a list it lacks
SHOW_STALE = 20  # stale funding names listed by name; the rest are counted
PERIODS = (("train", "to 2024-06-30"), ("validation", "2024-07-01 to 2025-12-31"), ("test", "2026"))
LABELS = {
    "price_move_pct": "the price since the entry close, in percent: up is up, for a long and for a short",
    "result_pct": "what the side made: a long's is its price move; a short's is the price move with the sign turned, "
                  "so a short gains when its price falls",
    "vs_btc_pct": "the price move minus BTC's move over the same time",
    "spread_pct": "the long average price move minus the short average price move: the long result plus the short "
                  "result; null without a priced name on each side",
    "avg": "equal weight over the priced names of a side, as the ledger's rule weighs them",
    "rounding": "a name's figures to 0.1, as the Telegram alerts round them; the side averages and the spread to 0.01",
}
NAME_DIGITS = 1  # intraday_alerts.pct's: the page prints these as they are, so it and Telegram say the same number
PASS_RULE = ("the pre-registered pass rule (research/outside/ALT_LS_PREREG.md): the weekly spread has the same sign "
             "in train, validation and test, validation |t| is 2.5 or more, train and validation hold 40 weeks or "
             "more, and the 2026 hit rate is above 0.5 over at least 20 weeks of the live ledger")


def iso(epoch):
    return ia.iso(int(epoch))


def pct(value, digits=2):
    return None if value is None else round(value, digits) + 0.0  # + 0.0: no -0.0 in the file


def price(value):
    return None if value is None else float(f"{value:.6g}")


def read_json(path):
    try:
        with open(path) as fh:
            blob = json.load(fh)
    except (OSError, ValueError):
        return None
    return blob if isinstance(blob, dict) else None


# ---------------------------------------------------------------- funding, from the end of each panel file
def last_dates(path, chunk=8192):
    """(the date on the file's last row, the date of its last non-empty funding_rate cell) of a data/panel_xs file,
    read from the end in growing chunks; (None, None) when it cannot be read, and a None funding date when the file has
    no funding_rate column or no value in it."""
    try:
        with open(path, "rb") as fh:
            header = fh.readline().decode("utf-8", "replace").strip().split(",")
            start = fh.tell()
            fh.seek(0, os.SEEK_END)
            size = fh.tell()
            if "date" not in header:
                return None, None
            at_date = header.index("date")
            col = next((c for c in ("funding_rate", "funding") if c in header), None)
            at_fund = header.index(col) if col else None
            last_row = None
            span = chunk
            while True:
                lo = max(start, size - span)
                fh.seek(lo)
                lines = fh.read(size - lo).decode("utf-8", "replace").splitlines()
                if lo > start:
                    lines = lines[1:]  # the first line of a chunk may be cut
                for line in reversed(lines):
                    fields = line.split(",")
                    day = fields[at_date][:10] if len(fields) > at_date else ""
                    if not ia.DAY.match(day):
                        continue
                    last_row = last_row or day
                    if at_fund is None:
                        return last_row, None
                    if len(fields) > at_fund and ia.number(fields[at_fund]) is not None:
                        return last_row, day
                if lo <= start:
                    return last_row, None
                span *= 4
    except OSError:
        return None, None


def closes(path):
    """The dated closes of a data/panel_xs file, a date's first row only, as intraday_alerts.entry_close counts them."""
    count, seen = 0, set()
    try:
        with open(path, newline="") as fh:
            reader = csv.DictReader(fh)
            if not {"date", "close"} <= set(reader.fieldnames or []):
                return 0
            for row in reader:
                when = (row.get("date") or "")[:10]
                if when in seen:
                    continue
                seen.add(when)
                if ia.number(row.get("close")) is not None:
                    count += 1
    except OSError:
        return 0
    return count


def board_file(got):
    """The file alt_ls_board.load_xs reads for a name: the first, in sorted order, with 365 closes or more (it skips a
    shorter one and the next file wins). A name with one file is not read here: under a year it is not on the board."""
    if len(got) < 2:
        return got[0] if got else None
    return next((path for path in got if closes(path) >= 365), None)


def funding_day(files, sym):
    """The date of the last funding reading in the data/panel_xs file the board reads for the name."""
    path = board_file(files.get(sym) or [])
    return last_dates(path)[1] if path else None


def board_names(board):
    """(names, where from): the board's universe when its key lists it, else the names on its lists (the deciles)."""
    if not board:
        return [], "none"
    names = board.get("universe_names")
    if isinstance(names, list) and names:
        return sorted({str(n) for n in names}), "board_universe"
    lists = [r.get("symbol") for side in ("longs", "shorts") for r in board.get(side) or [] if isinstance(r, dict)]
    excluded = board.get("excluded") or {}
    lists += [s for k in ("longs_crowded", "shorts_washed") for s in excluded.get(k) or []]
    return sorted({str(n) for n in lists if n}), "board_lists"


def last_days(board, files):
    """{name: (the date of its last row, the date of its last funding reading)} for each of the board's names, from the
    data/panel_xs file the board reads for it."""
    seen = {}
    for sym in board_names(board)[0]:
        path = board_file(files.get(sym) or [])
        seen[sym] = last_dates(path) if path else (None, None)
    return seen


def panel_day(files, sym):
    """The date of the last row of the data/panel_xs file the board reads for a name (BTC's, for one), or None."""
    path = board_file(files.get(sym) or [])
    return last_dates(path)[0] if path else None


def funding(board, files, seen=None):
    """The funding block: how fresh the funding behind the board's names is on the panel now, and at the board's
    build. Also {name: date of its last reading}. seen: last_days(board, files), when already read."""
    names, source = board_names(board)
    seen = last_days(board, files) if seen is None else seen
    days = [row for row, _ in seen.values() if row]
    ref = max(days) if days else None
    fresh, stale, none = [], [], []
    for sym, (_, fund_day) in seen.items():
        if fund_day is None:
            none.append(sym)
        elif ref and (date.fromisoformat(ref) - date.fromisoformat(fund_day)).days <= FUND_MAX_AGE_DAYS:
            fresh.append(sym)
        else:
            stale.append((fund_day, sym))
    dated = [fund_day for _, fund_day in seen.values() if fund_day]
    at_build = (board or {}).get("funding_fresh") or {}
    return {
        "max_age_days": FUND_MAX_AGE_DAYS,
        "rule": (f"the board's crowding filter reads a name's funding only when the reading is at most "
                 f"{FUND_MAX_AGE_DAYS} days older than the list's date (owner decision 2026-12-17); a name without "
                 "one is not filtered"),
        "names_from": source, "names": len(names), "ref_day": ref,
        "fresh": len(fresh), "stale": len(stale), "none": len(none),
        "newest": max(dated) if dated else None, "oldest": min(dated) if dated else None,
        "stale_names": [sym for _, sym in sorted(stale)][:SHOW_STALE], "none_names": sorted(none)[:SHOW_STALE],
        "at_build": {k: at_build.get(k) for k in ("as_of", "universe", "fresh", "stale", "none", "newest_stale")},
    }, {sym: fund_day for sym, (_, fund_day) in seen.items()}


# ---------------------------------------------------------------- the history test
def history_test(board):
    """The rule's history test, judged by the pre-registration's pass rule from the board's own periods. verdict:
    failed, history_passed (the live ledger's 20 weeks are still to be judged, and not here), or unknown."""
    periods = ((board or {}).get("history") or {}).get("periods") or {}
    rows = []
    for name, span in PERIODS:
        p = periods.get(name) or {}
        mean, t = ia.number(p.get("spread_mean")), ia.number(p.get("spread_t"))
        rows.append({"name": name, "span": span, "weeks": p.get("weeks"),
                     "spread_pct_week": pct(mean * 100) if mean is not None else None,
                     "t": round(t, 2) + 0.0 if t is not None else None})
    known = [r for r in rows if r["spread_pct_week"] is not None and r["t"] is not None]
    if len(known) < 3:
        return {"verdict": "unknown", "rule": PASS_RULE, "periods": rows,
                "text": "The board's history is not on file, so its test cannot be shown."}
    signs = {math.copysign(1, r["spread_pct_week"]) for r in known if r["spread_pct_week"] != 0}
    same_sign = len(signs) == 1 and all(r["spread_pct_week"] != 0 for r in known)
    weeks = sum(r["weeks"] or 0 for r in rows[:2])
    passed = same_sign and abs(rows[1]["t"]) >= 2.5 and weeks >= 40
    said = ", ".join(f"{r['spread_pct_week']:+.2f}% ({r['name']}, {r['weeks']} weeks, t {r['t']:.2f})" for r in known)
    luck = "; none is distinguishable from luck" if all(abs(r["t"]) < 2 for r in known) else ""
    text = (f"This rule {'passed' if passed else 'failed'} its history test: the weekly long-minus-short spread was "
            f"{said}{luck}. The test needs the same sign in all three periods and a validation |t| of 2.5 or more"
            + (", and then 20 live weeks with a hit rate above 0.5, still to come." if passed else "."))
    return {"verdict": "history_passed" if passed else "failed", "rule": PASS_RULE, "periods": rows, "text": text}


# ---------------------------------------------------------------- the week
def monday_of(day):
    return day - timedelta(days=day.weekday())


def appended(path):
    """The last day panel_append is done with, as regime_tester.ls_core.appended reads ops/panel_append_state.json, or
    "" when the state does not say one."""
    state = read_json(path) or {}
    day = state.get("day") if state.get("done") is True else ""
    return day if isinstance(day, str) else ""


def board_waits(names, seen, week, done, now, btc_day):
    """What the board's first write of the list of Monday `week` waits for: that Monday's daily bars, at any hour from
    its close (the Tuesday's 00:00 UTC); and until MAKE_DO_HOUR UTC on the Tuesday what alt_ls_board.not_listed_yet
    waits for (its LEDGER-WAIT line): panel_append done with that Monday (done: appended()), and READY_SHARE of the
    names that had funding in the six days before having that Monday's.

    The bars: the board ranks the panel's last Monday, and stops when BTC ends before the names, so without that
    Monday's row for BTC and for its names no run writes the list, at any hour (it would rank the Monday before, which
    the ledger has). The desk runs the board only once Monday's bars are whole on file (desk_run.freeze, its WAIT line).
    So they are on file (bars.on_file) when BTC and some of the names have a row of that Monday and, until panel_append
    is done with it, every name that had a row in the six days before.

    Counted from the files the board reads: names is its universe (its key's universe_names), seen each name's last
    row and last funding date (last_days()), btc_day BTC's last row (panel_day()). A name whose last reading is on that
    Monday or later has it; one whose last reading is in the six days before lacks it; one with an older reading or
    none is not counted, as the board leaves out a name without funding in those six days. text is None when nothing
    is waited for: the next board run writes it."""
    due = ia.midnight(ia.add_days(week, 1))  # that Monday's close: panel_append stores its bars from then on
    until = due + MAKE_DO_HOUR * 3600
    since = ia.add_days(week, -6)
    row = {sym: (seen.get(sym) or (None, None))[0] or "" for sym in names}
    fund_day = {sym: (seen.get(sym) or (None, None))[1] or "" for sym in names}
    had = [sym for sym in names if fund_day[sym] >= since]
    got = sum(1 for sym in had if fund_day[sym] >= week)
    need = next(n for n in range(len(had) + 1) if n / len(had) >= READY_SHARE) if had else 0
    append_done = bool(done) and done >= week
    live = [sym for sym in names if row[sym] >= since]
    barred = sum(1 for sym in live if row[sym] >= week)
    btc = (btc_day or "") >= week
    bars = btc and (barred > 0 or not live) and (append_done or barred == len(live))
    what = []
    if not bars and now >= due:  # before that close they are not due, and the append wait below says it
        what.append(f"{week}'s daily bars on data/panel_xs ({barred} of the {len(live)} names have one, BTC "
                    f"{'has' if btc else 'has not'}; ops/panel_append_state.json: {done or 'no day done'})")
    if now < until:
        if not append_done and (bars or now < due):
            what.append(f"panel_append to be done with {week} (ops/panel_append_state.json: {done or 'no day done'})")
        if got < need:
            what.append(f"{week}'s funding: {got} of the {len(had)} names have it, {need} needed")
    return {"day": week, "append_done": append_done,
            "bars": {"on_file": bars, "names": barred, "of": len(live), "btc": btc},
            "funded": got, "of": len(had), "needed": need,
            "until": iso(until), "ready": not what, "text": "waits for " + " and ".join(what) if what else None}


def desk_takes(paths, now, cfg):
    """Whether the paper desk takes the board's list, and so runs the board for a Monday's list it lacks at :50 each
    hour of the Tuesday (desk_run.freeze, make_list) and freezes it as soon as it is written: ops/desk.json switched on
    with first_rule ALT_LS and LS2 not scored yet (a verdict gives the desk an LS2 book, never this list; the rule is
    read as intraday_alerts.list_due reads it), and the desk's key in use (intraday_alerts.read_desk) and not stopped.
    Otherwise only the daily refresh runs the board."""
    config, study = read_json(paths["desk_config"]) or {}, read_json(paths["ls2"]) or {}
    rule = study.get("held_by_desk") if study.get("stage") == "scored" else config.get("first_rule")
    if config.get("enabled") is not True or rule != ALT_LS:
        return False
    try:
        key, _ = ia.read_desk(paths["desk"], now, cfg)
    except (AttributeError, TypeError, ValueError):  # a key without its dates is no key in use
        return False
    return key is not None and not (key.get("live") or {}).get("stopped")


def desk_run_at(after):
    """Epoch seconds of the desk's first run at or after `after` (its :50 slot)."""
    at = after - after % 3600 + DESK_MINUTE * 60
    return at if at >= after else at + 3600


def next_list(weeks, listed, pending, open_w, now, waits=None, desk=False):
    """The next list: the pending one (written, not entered yet), else the first Monday whose list is not written and
    whose week has not ended. It is entered at the close of the Tuesday after that Monday (24:00 UTC).

    Who writes it: the board, at its first run once nothing it waits for is missing (waits, board_waits), and from
    MAKE_DO_HOUR UTC on the Tuesday with what is on file. With the paper desk taking the list (desk, desk_takes) that is
    the desk's run at :50 each hour of the Tuesday, or the 06:35 daily refresh if it comes first: about 02:50, at 06:35,
    or at the 16:50 run at the latest. Without it only the daily refresh runs the board: 06:35 on the Tuesday, and a list
    that waits then is written by the next one, after its entry close. write_at is the run that writes it at the latest
    (the next run when nothing is waited for), unless the desk itself waits first (its own WAIT line: the book not
    marked through Monday, or Monday's bars and holes as it counts them over every contract), which its DESK-LATE line
    names from 17:00. Without Monday's bars on data/panel_xs (board_waits: bars, due from the Tuesday 00:00 UTC) no run
    writes it, at any hour: write_at is None then, and the first run after they come writes it.

    Late only once the Tuesday close has passed without the list, as the desk's DESK-LATE and missed week have it. The
    next daily refresh writes it then, once Monday's bars are on file (alt_ls_board writes the panel's last Monday
    whenever the ledger lacks it, and after MAKE_DO_HOUR waits for nothing else), and it is a position from that close,
    each name listed late; the paper desk freezes nothing after an entry close, so it holds nothing that week."""
    if pending:
        week, done = pending, True
    else:
        week = monday_of(datetime.fromtimestamp(now, timezone.utc).date())
        if open_w:
            week = max(week, date.fromisoformat(open_w) + timedelta(days=7))
        while week.isoformat() in weeks or ia.week_times(week.isoformat())["exit_at"] <= now:
            week += timedelta(days=7)
        week, done = week.isoformat(), False
    t = ia.week_times(week)
    names = weeks.get(week, [])
    days = sorted({d for (w, _), d in listed.items() if w == week and ia.DAY.match(d or "")})
    late = not done and now >= t["entry_at"]
    wait = None if done or waits is None else waits(week)
    tuesday = ia.midnight(t["entry_date"])
    until = tuesday + MAKE_DO_HOUR * 3600
    refresh = max(refresh_on(t["entry_date"]), refresh_after(now))  # the first refresh with Monday's row
    upto = f"from {MAKE_DO_HOUR:02d}:00 UTC on {t['entry_date']} with what is on file"
    if done:
        write_at, by = None, f"the board, on {days[0]}" if days else "the board"
    elif wait is not None and not wait["bars"]["on_file"] and now >= tuesday:  # due: no run writes it before them
        write_at = None
        first = (f"the paper desk's run at :{DESK_MINUTE} each hour on {t['entry_date']} or the daily refresh at "
                 f"{DAILY_REFRESH} UTC, whichever comes first once nothing is missing, and {upto}; if they come after "
                 "the paper desk's last run before the entry close, "
                 if desk and not late and desk_run_at(max(now, tuesday)) < t["entry_at"] else
                 f"the daily refresh at {DAILY_REFRESH} UTC on {t['entry_date']} if nothing it waits for is missing "
                 "then; if not, " if not desk and refresh < t["entry_at"] else "")
        by = (f"the board, once {week}'s daily bars are on data/panel_xs (no run can write it before): {first}the "
              f"first daily refresh after they are, after the entry close of {t['entry_date']}, a position from that "
              "close with each name listed late")
    elif late:
        write_at = refresh_after(now)
        by = (f"the next daily refresh, at {DAILY_REFRESH} UTC on {iso(write_at)[:10]}, after the entry close of "
              f"{t['entry_date']}: no run wrote it before that close")
    elif desk:
        ready = wait is None or wait["ready"]
        write_at = min(desk_run_at(max(now, tuesday)), refresh) if ready else desk_run_at(max(now, until))
        if write_at < t["entry_at"]:
            by = (f"the board, at the paper desk's run at :{DESK_MINUTE} each hour on {t['entry_date']} or the daily "
                  f"refresh at {DAILY_REFRESH} UTC, whichever comes first once nothing is missing, and {upto}: by the "
                  f"{iso(desk_run_at(max(now, until)))[11:16]} UTC run at the latest")
        else:  # the desk's last run of the Tuesday (23:50) has passed: the close comes first
            write_at = refresh_after(now)
            by = (f"the next daily refresh, at {DAILY_REFRESH} UTC on {iso(write_at)[:10]}, after the entry close of "
                  f"{t['entry_date']}: the paper desk's last run before it has passed")
    else:
        write_at = refresh
        by = (f"the board, at the daily refresh at {DAILY_REFRESH} UTC on {iso(write_at)[:10]}"
              + (f", after the entry close of {t['entry_date']}: the paper desk does not take this list, so no run "
                 "writes it before" if write_at >= t["entry_at"] else
                 f", if nothing it waits for is missing then (else the next refresh, after the entry close: the paper "
                 "desk does not take this list, so no run writes it between)"))
    return {"week": week, "listed": done, "listed_at": days[0] if days else None,
            "list_day": t["entry_date"], "writer": "paper_desk" if desk else "daily_refresh",
            "listed_by": by, "waits": wait, "late": late,
            "write_at": iso(write_at) if write_at is not None else None,
            "entry_date": t["entry_date"], "entry_at": iso(t["entry_at"]),
            "longs": [s for side, s in names if side == "long"], "shorts": [s for side, s in names if side == "short"],
            "paper": None}


# ---------------------------------------------------------------- the paper desk and the same list
def frozen(paths, week):
    """(the paper desk's frozen targets of Monday `week`, a problem) from results/desk_targets/<week>.json, taken as
    desk_run.read_targets takes them: a file changed since it was frozen, or frozen from its entry close on, is not
    used, by the desk either. (None, None) without a file."""
    path = os.path.join(paths["targets"], f"{week}.json")
    if not os.path.exists(path):
        return None, None
    got = read_json(path)
    name = f"results/desk_targets/{week}.json"
    if got is None:
        return None, f"{name} unreadable"
    stamp = got.pop("provenance", None) or {}
    if got.get("week") != week or stamp.get("payload_sha256") != payload_sha256(got):
        return None, f"{name} was changed after it was frozen: not used, and the paper desk refuses it too"
    if str(got.get("frozen_at")) >= iso(ia.week_times(week)["entry_at"]):
        return None, f"{name} was written after its entry close: the paper desk does not use it either"
    return got, None


def desk_began(paths, week):
    """Whether the paper desk had frozen a list of Monday `week` or of an earlier one (results/desk_targets/<W>.json,
    any rule): its book starts with its first list, and until then it counts no week as missed."""
    try:
        got = os.listdir(paths["targets"])
    except OSError:
        return False
    return any(n.endswith(".json") and ia.DAY.match(n[:-5]) and n[:-5] <= week for n in got)


def paper_list(paths, week, names, entered, desk, began=True):
    """What the paper desk holds of the board's list of Monday `week` (names, [(side, symbol)] as the ledger has them),
    and the problems found: (block, {'side SYM': (held, why)}, problems). entered: whether its entry close has passed.
    began: whether the desk had frozen a list of that week or an earlier one (desk_began; build asks it of the open
    week).

    status  frozen      the desk froze a list of that week: the board's (rule ALT_LS: held and left out name by name,
                        same_list says whether its names are the ledger's) or another rule's (LS2: same_list null)
            not_frozen  none yet, the entry close to come, and the desk takes the board's list: it freezes it at its
                        first run after the board writes it
            missed      none, the entry close passed, and the desk takes the board's list: it holds nothing that week
            none        none, and the desk does not take the board's list (off, stopped, or holding LS2's); or (began
                        false) its book had not started by that week, as when it was switched on after its entry close:
                        the desk counts no week missed before its first list
            refused     a file the desk does not use either (changed, or frozen from its entry close on)
            no_file     (the open week, set by build) none, but the desk's key holds names that week: a problem, and each
                        name says whether the paper book holds it"""
    got, problem = frozen(paths, week)
    block = {"week": week, "status": None, "rule": None, "frozen_at": None, "held": None, "left_out": [],
             "same_list": None, "text": None}
    if got is None:
        early = desk and entered and not began
        status = "refused" if problem else "none" if early else "missed" if desk and entered else \
            "not_frozen" if desk else "none"
        text = problem if problem else (
            "The paper desk's book had not started by this week: it froze no list of this week or an earlier one, and "
            "its book starts with the first list it freezes, so it holds nothing this week.") if early else {
                "missed": "The paper desk froze no list for this week, so it holds nothing this week.",
                "not_frozen": "Not frozen by the paper desk yet: it freezes the list at its first run after the board "
                              "writes it.",
                "none": "The paper desk does not take the board's list (ops/desk.json off or on another rule, its book "
                        "stopped, or its key not in use), so it freezes none of it."}[status]
        return {**block, "status": status, "text": text}, {}, [problem] if problem else []
    rule, problems = got.get("rule"), []
    held = {f"{p['side']} {p['symbol']}" for p in got.get("positions") or []}
    left = {f"{d['side']} {d['symbol']}": str(d.get("reason")) for d in got.get("dropped") or []}
    ours = {f"{side} {sym}" for side, sym in names}
    per = {}
    for key in ours:
        side, sym = key.split(" ", 1)
        other = f"{'short' if side == 'long' else 'long'} {sym}"
        why = None if key in held else left.get(key) or (
            f"the paper book holds it {other.split(' ')[0]}" if other in held else "not in the paper book")
        per[key] = (key in held, why)
    same = None
    if rule == ALT_LS:
        theirs = held | {key for key in left if (week, *key.split(" ", 1)) not in LATE}
        same = theirs == ours
        if not same:
            problems.append(f"the paper desk froze other names for {week} than results/ls_ledger.csv has: only in the "
                            f"ledger {sorted(ours - theirs) or 'none'}, only in the frozen list "
                            f"{sorted(theirs - ours) or 'none'}; the ledger's are shown and counted here and in Telegram, "
                            "the frozen list is the paper book")
    longs = sum(1 for key in held if key.startswith("long "))
    count = {"long": longs, "short": len(held) - longs}
    if rule == ALT_LS:
        out = sorted((key for key in ours if not per[key][0]), key=lambda k: (k.split(" ")[0] != "long", k))
        text = (f"Frozen by the paper desk at {got.get('frozen_at')}: it holds {longs} long and {count['short']} short of "
                f"this list" + (f", and leaves out {len(out)}, each with its reason." if out else ", all of it."))
    else:
        out = []
        text = (f"The paper desk holds another list this week, frozen at {got.get('frozen_at')} by {rule}: "
                f"{longs} long and {count['short']} short, on the Desk tab.")
    return {**block, "status": "frozen", "rule": rule, "frozen_at": got.get("frozen_at"), "held": count,
            "left_out": [{"side": key.split(" ")[0], "symbol": key.split(" ", 1)[1], "why": per[key][1]} for key in out],
            "same_list": same, "text": text}, per, problems


def late_rows(week):
    """The rows of `week` that alt_ls_board.LATE keeps as a record and never as a position."""
    return [{"side": side, "symbol": sym, "why": "written after the week's entry close: kept as a record, never a position"}
            for (w, side, sym) in sorted(LATE) if w == week]


def build(now, paths=None):
    """The key, from the files in paths (PATHS by default) at epoch seconds `now`."""
    paths = {**PATHS, **(paths or {})}
    cfg, problems = ia.load_config(paths["config"])
    board = read_json(paths["board"])
    files = ia.panel_files(paths["panel_xs"])
    seen = last_days(board, files)
    fund, fund_day = funding(board, files, seen)
    out = {"schema": SCHEMA, "generated_at": iso(now),
           "about": ("The long/short board's open week marked to the live Binance price, in percent. Equal weight, as "
                     "the ledger's rule. No position size is shown."),
           "labels": LABELS,
           "week": None, "longs": [], "shorts": [], "sides": None, "spread_pct": None, "btc": None, "unpriced": [],
           "prices": None, "funding": fund, "board": None, "next_list": None, "history_test": history_test(board),
           "problems": [f"ops/alerts.json: {p}" for p in problems]}
    if board:
        try:
            built = iso(os.path.getmtime(paths["board"]))
        except OSError:
            built = None
        out["board"] = {"as_of": board.get("as_of"), "built_at": built, "universe": board.get("universe"),
                        "mode": board.get("mode"), "rebuilt_by": f"the daily refresh at {DAILY_REFRESH} UTC",
                        "next_build_at": next_refresh(now)}
    else:
        out["problems"].append("dashboard/keys/ls_board.json missing or unreadable")
    try:
        weeks, listed = ia.read_ledger(paths["ledger"])
    except (OSError, ValueError) as exc:
        out["problems"].append(f"results/ls_ledger.csv unreadable: {type(exc).__name__}")
        return out
    open_w, pending = ia.pick_weeks(weeks, now)
    desk, done, universe = desk_takes(paths, now, cfg), appended(paths["append_state"]), board_names(board)[0]
    btc_day = panel_day(files, "BTC")
    nl = out["next_list"] = next_list(weeks, listed, pending, open_w, now,
                                      lambda week: board_waits(universe, seen, week, done, now, btc_day), desk)
    nl["paper"], _, said = paper_list(paths, nl["week"], weeks.get(nl["week"], []), nl["late"], desk)
    out["problems"] += said
    if out["board"] and nl["writer"] == "paper_desk" and not nl["listed"] and not nl["late"] and \
            nl["write_at"] is not None and now >= ia.midnight(nl["entry_date"]):
        # the Tuesday of a list the board has not written: the desk runs it at :50 each hour until it has, once
        # Monday's bars are on file (before, the desk waits for them and runs nothing)
        out["board"].update(rebuilt_by=f"the daily refresh at {DAILY_REFRESH} UTC, and on the Tuesday of a list not "
                                       f"written yet the paper desk's run at :{DESK_MINUTE} each hour",
                            next_build_at=iso(min(desk_run_at(now), refresh_after(now))))
    if open_w is None:
        out["week"] = {"week": None, "status": "none", "why": "results/ls_ledger.csv has no week open at this time"}
        return out
    t = ia.week_times(open_w)
    held = weeks[open_w]
    days = sorted({d for (w, _), d in listed.items() if w == open_w and ia.DAY.match(d or "")})
    out["week"] = {"week": open_w, "status": "open", "entry_date": t["entry_date"], "entry_at": iso(t["entry_at"]),
                   "exit_date": t["exit_date"], "exit_at": iso(t["exit_at"]), "listed_at": days[0] if days else None,
                   "not_positions": late_rows(open_w), "paper": None}
    # before its first list the desk counts no week missed (switched on after the open week's entry close, say)
    out["week"]["paper"], per, said = paper_list(paths, open_w, held, True, desk, desk_began(paths, open_w))
    out["problems"] += said
    # the paper book as the Telegram alerts read it (intraday_alerts.run: read_desk, paper_book), for the price the desk
    # booked each coin's entry at: not at all when its key is old or the alerts' desk_lines are off
    legs = None
    if cfg["desk_lines"]:
        try:
            book = ia.paper_book(ia.read_desk(paths["desk"], now, cfg)[0])
        except (AttributeError, KeyError, TypeError, ValueError) as exc:  # the alerts guard it the same way
            book = None
            out["problems"].append(f"dashboard/keys/desk.json not read: {type(exc).__name__}")
        legs = book["legs"] if book and book["week"] == open_w else None
    if legs and out["week"]["paper"]["status"] in ("missed", "none"):
        out["week"]["paper"].update(
            status="no_file", text=f"The paper desk's key holds names this week, but its frozen list (results/desk_targets/"
                                   f"{open_w}.json) is not on file here: each name says whether the paper book holds it.")
        out["problems"].append(f"dashboard/keys/desk.json holds names in the week of {open_w}, and "
                               f"results/desk_targets/{open_w}.json is not on file")
    names = [sym for _, sym in held] + ["BTC"]
    prices, at, source = ia.read_marks(now, cfg, paths["marks"], paths["store"], names)
    stale = at is None or now - at > cfg["marks_max_age_min"] * 60
    out["prices"] = {"as_of": iso(at) if at is not None else None, "source": source if prices is not None else None,
                     "kind": "Binance mark price", "max_age_min": cfg["marks_max_age_min"], "stale": stale,
                     "why": None if prices is not None else source}
    prices = prices or {}
    # the first hours of a week, before panel_append writes the entry row (about 00:45 UTC): not yet, not a fault. The
    # alerts wait entry_grace_hours before they name it
    early = now - t["entry_at"] < cfg["entry_grace_hours"] * 3600

    def no_entry(of=""):
        return (f"the {t['entry_date']} close{of} is not on data/panel_xs yet: panel_append adds it after 00:00 UTC"
                if early else f"no {t['entry_date']} close{of} on data/panel_xs")
    btc_entry = ia.entry_close(files.get("BTC", []), t["entry_date"])
    btc_mark = prices.get("BTC")
    btc_move = (btc_mark / btc_entry - 1) * 100 if btc_entry and btc_mark else None
    out["btc"] = {"entry": price(btc_entry), "price": price(btc_mark), "move_pct": pct(btc_move),
                  "why_unpriced": None if btc_move is not None else
                  (no_entry(" for BTC") if not btc_entry else "no live BTC mark")}
    late = {sym: d for (w, key), d in listed.items() if w == open_w and ia.DAY.match(d or "") and d > t["entry_date"]
            for sym in [key.split(" ", 1)[1]]}
    ratio = cfg["mark_sanity_ratio"]
    # the alerts' record of this week: the last accepted mark of each name (a mark near it is a move, as
    # intraday_alerts.book takes it) and the entry it took, once a week, for each name
    rec = ia.load_state(paths["alerts_state"]).get("week")
    rec = rec if isinstance(rec, dict) and rec.get("week") == open_w else {}
    seen, taken = (rec.get(k) if isinstance(rec.get(k), dict) else {} for k in ("last", "entries"))
    moves = {"long": [], "short": []}
    for side, sym in held:
        key = f"{side} {sym}"
        entry, mark = ia.entry_close(files.get(sym, []), t["entry_date"]), prices.get(sym)
        booked = legs[key][1] if legs and key in legs else None
        mine = per.get(key) if legs is None else (key in legs, None if key in legs else per.get(key, (0, None))[1]
                                                 or "not in the paper book")
        if entry is not None and booked and abs(entry / booked - 1) > PRICE_GAP:
            out["problems"].append(f"{key}: data/panel_xs's {t['entry_date']} close {price(entry)} is "
                                   f"{abs(entry / booked - 1) * 100:.1f}% off the {price(booked)} the paper desk booked: "
                                   "this page and Telegram count the panel's, the paper book its own")
        # no panel close: the price the desk booked, as intraday_alerts.book takes it, so the two count the same names.
        # Telegram keeps the entry it took first for the whole week: that one, where it differs (a panel close that came
        # or changed later), so the two count the same moves
        entry, entry_from = (entry, "data/panel_xs") if entry is not None else (booked, "paper desk" if booked else None)
        kept = ia.number(taken.get(key))
        if kept is not None and kept > 0 and kept != entry:
            entry, entry_from = kept, "paper desk" if booked is not None and kept == booked else "data/panel_xs"
        last = seen.get(key)
        last = ia.number(last.get("mark")) if isinstance(last, dict) else None
        refs = [entry] + ([last] if last is not None and last > 0 else [])
        why = None
        if entry is None:
            why = no_entry()
        elif not prices:
            why = f"no prices: {source}"
        elif mark is None:
            why = ("no live mark: not in data/intraday/marks.json, so not a Binance USDT perpetual"
                   if source == ia.MARKS_FILE else "not in the top-100 5-minute store (data/intraday/marks.json missing)")
        elif not any(1 / ratio <= mark / ref <= ratio for ref in refs):
            why = (f"the live mark is more than {ratio:g} times off the entry"
                   + (" and off the last mark the alerts took" if len(refs) > 1 else "")
                   + ": another contract or a real jump")
        move = None if why else (mark / entry - 1) * 100
        result = None if move is None else (move if side == "long" else 0.0 - move)
        row = {"symbol": sym, "entry": price(entry), "entry_from": entry_from, "price": price(mark),
               "price_move_pct": pct(move, NAME_DIGITS), "result_pct": pct(result, NAME_DIGITS),
               "vs_btc_pct": pct(move - btc_move, NAME_DIGITS) if move is not None and btc_move is not None else None,
               "fund_date": fund_day[sym] if sym in fund_day else funding_day(files, sym),
               "listed_late": late.get(sym), "why_unpriced": why,
               "paper": None if mine is None else {"held": mine[0], "why": mine[1], "entry": price(booked)}}
        out["longs" if side == "long" else "shorts"].append(row)
        if why:
            out["unpriced"].append({"side": side, "symbol": sym, "why": why})
        else:
            moves[side].append(move)

    def side(name):
        got, n = moves[name], sum(1 for s, _ in held if s == name)
        avg = sum(got) / len(got) if got else None
        sign = 1 if name == "long" else -1
        return {"names": n, "priced": len(got), "avg_price_move_pct": pct(avg),
                "avg_result_pct": pct(sign * avg) if avg is not None else None,
                "avg_vs_btc_pct": pct(avg - btc_move) if avg is not None and btc_move is not None else None}
    out["sides"] = {"long": side("long"), "short": side("short")}
    if moves["long"] and moves["short"]:
        # the long result plus the short result as the key gives them, so the three figures shown together add up
        out["spread_pct"] = pct(out["sides"]["long"]["avg_result_pct"] + out["sides"]["short"]["avg_result_pct"])
    return out


def refresh_on(day):
    """Epoch seconds of the daily refresh on `day` (ISO date)."""
    hour, minute = (int(x) for x in DAILY_REFRESH.split(":"))
    return ia.midnight(day) + hour * 3600 + minute * 60


def refresh_after(now):
    """Epoch seconds of the next daily refresh after now."""
    at = refresh_on(ia.utc_day(now))
    return at if at > now else at + 86400


def next_refresh(now):
    """The next daily refresh, in ISO UTC: the board is rebuilt then."""
    return iso(refresh_after(now))


# ---------------------------------------------------------------- writing
def encode(payload):
    """The key's bytes: NaN and inf refused (allow_nan=False), so a browser can always parse what is pushed."""
    return (json.dumps(payload, indent=1, allow_nan=False, sort_keys=False) + "\n").encode()


def write_bytes(path, data):
    """Whole or not at all: a tmp file beside it, flushed and synced, renamed over it."""
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = f"{path}.{os.getpid()}.tmp"
    try:
        with open(tmp, "wb") as fh:
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, path)
    except BaseException:
        if os.path.exists(tmp):
            os.remove(tmp)
        raise


def same(old, data):
    """True when GitHub's file says what data says, generated_at aside."""
    if old is None:
        return False
    try:
        a, b = json.loads(old), json.loads(data)
    except ValueError:
        return False
    return isinstance(a, dict) and isinstance(b, dict) and \
        {k: v for k, v in a.items() if k != "generated_at"} == {k: v for k, v in b.items() if k != "generated_at"}


# ---------------------------------------------------------------- publishing
def publish(data, message, dash, wait=None, tries=TRIES):
    """Put data on GitHub's main as ls_live.json. (result, detail): result is pushed, unchanged, skipped (a recover
    holds the lock) or failed."""
    import inbox_lib  # its hold of recover.lock, which recover.py and the scheduler wait out
    import recover
    wait = LOCK_WAIT if wait is None else wait
    repo = Path(dash)
    if not (repo / ".git").exists():
        return "failed", f"{repo} is not a git checkout"
    with inbox_lib.git_lock(wait) as held:
        if not held:
            return "skipped", "a recover holds ops/locks/recover.lock; it writes this key into data.json and pushes it"
        return _publish(recover, repo, data, message, tries, time.monotonic() + inbox_lib.NET_TIMEOUT)


def _publish(recover, repo, data, message, tries, deadline):
    def local(*args):
        p = recover.git(repo, *args, timeout=120)
        return p.stdout.strip() if p.returncode == 0 else ""

    def net(*args):
        left = deadline - time.monotonic()
        if left < 0.5:
            return subprocess.CompletedProcess(args, 124, "", f"git {args[0]} not tried: GitHub took too long before")
        try:
            return recover.git(repo, *args, auth=True, timeout=left, extra_env={"GIT_TERMINAL_PROMPT": "0"})
        except subprocess.TimeoutExpired:
            return subprocess.CompletedProcess(args, 124, "", f"git {args[0]} timed out")

    def said(p):
        """git's own words, without its 'To <url>' line: the remote's reason ('remote: ...') comes first."""
        kept = "\n".join(ln for ln in (p.stderr or "").splitlines() if not ln.startswith("To "))
        return (recover.tail(kept, 4) or f"exit {p.returncode}")[:240]

    refused, before = "", ""
    for _ in range(tries):
        f = net("fetch", "-q", "origin", f"+refs/heads/main:{TRACKING}")
        if f.returncode != 0:
            return "failed", f"fetch: {said(f)}"
        tip = local("rev-parse", "--verify", "-q", TRACKING)
        if not tip:
            return "failed", "origin/main cannot be read after the fetch"
        if same(blob(repo, tip), data):
            return "unchanged", f"GitHub's {PUBLISHED} at {tip[:10]} says the same; {follow(recover, repo, tip)}"
        if refused and tip == before:
            return "failed", f"push refused: {refused}"
        before = tip
        try:
            commit = build_commit(recover, repo, tip, data, message)
        except RuntimeError as exc:
            return "failed", str(exc)[:200]
        p = net("push", "-q", "origin", f"{commit}:refs/heads/main")
        if p.returncode == 0:
            recover.git(repo, "update-ref", TRACKING, commit)
            return "pushed", f"{commit[:10]} on {tip[:10]}; {follow(recover, repo, commit)}"
        refused = said(p)
    return "failed", f"main moved at each of {tries} tries; last: {refused}"


def blob(repo, rev):
    p = subprocess.run(["git", "cat-file", "blob", f"{rev}:{PUBLISHED}"], cwd=str(repo), capture_output=True)
    return p.stdout if p.returncode == 0 else None


def build_commit(recover, repo, tip, data, message):
    """A commit on tip that changes only ls_live.json, made in an index of its own: the checkout is not touched."""
    scratch = recover.git(repo, "rev-parse", "--git-path", "ls-live.index").stdout.strip()
    scratch = scratch if os.path.isabs(scratch) else str(repo / scratch)
    env = {"GIT_INDEX_FILE": scratch}

    def must(*args):
        p = recover.git(repo, *args, extra_env=env, timeout=120)
        if p.returncode != 0:
            raise RuntimeError(f"git {args[0]}: {(recover.tail(p.stderr) or f'exit {p.returncode}')[:160]}")
        return p.stdout.strip()

    for left in (scratch, scratch + ".lock"):  # of a run that was killed; one run at a time, under the lock
        Path(left).unlink(missing_ok=True)
    try:
        must("read-tree", tip)
        h = subprocess.run(["git", "hash-object", "-w", "--stdin"], cwd=str(repo), input=data, capture_output=True)
        if h.returncode != 0:
            raise RuntimeError(f"git hash-object: {h.stderr.decode(errors='replace')[:160]}")
        must("update-index", "--add", "--cacheinfo", f"100644,{h.stdout.decode().strip()},{PUBLISHED}")
        return must("commit-tree", must("write-tree"), "-p", tip, "-m", message)
    finally:
        Path(scratch).unlink(missing_ok=True)


def follow(recover, repo, target):
    """Move the box's checkout to target when ls_live.json commits are all it lacks, so the research job's check does
    not read the box as behind. Anything else (its own commits GitHub lacks, a merged pull request, an open merge, an
    edit in the way) is left to recover.py, which merges both. Returns what happened, in words."""
    def ok(*args):
        return recover.git(repo, *args, timeout=120)
    if ok("symbolic-ref", "--short", "-q", "HEAD").stdout.strip() != "main":
        return "the checkout is not on main: not moved"
    if ok("rev-parse", "-q", "--verify", "MERGE_HEAD").returncode == 0:
        return "a merge is open in the checkout: not moved"
    head = ok("rev-parse", "HEAD").stdout.strip()
    if head == target:
        return "the checkout is at it"
    if ok("merge-base", "--is-ancestor", head, target).returncode != 0:
        return "the checkout has commits GitHub lacks: left to recover"
    names = ok("diff", "--name-only", head, target).stdout.split()
    if any(n != PUBLISHED for n in names):
        return "GitHub has other changes the checkout lacks: left to recover"
    m = ok("merge", "--ff-only", "-q", target)
    return "the checkout moved to it" if m.returncode == 0 else \
        f"the checkout did not move: {(recover.tail(m.stderr) or f'exit {m.returncode}')[:120]}"


# ---------------------------------------------------------------- the run
def lines(key):
    """What the run says, before its SUMMARY."""
    out = []
    week, f = key.get("week") or {}, key["funding"]
    if week.get("status") == "open":
        sides, p = key["sides"], key["prices"] or {}
        priced = sides["long"]["priced"] + sides["short"]["priced"]
        total = sides["long"]["names"] + sides["short"]["names"]
        out.append(f"ls_live: week {week['week']} open since the close of {week['entry_date']}; {priced} of {total} "
                   f"names priced at {p.get('as_of')} ({'STALE ' if p.get('stale') else ''}{p.get('source')}); spread "
                   f"{fmt(key['spread_pct'])}, long {fmt(sides['long']['avg_price_move_pct'])}, short "
                   f"{fmt(sides['short']['avg_price_move_pct'])} (price moves), BTC {fmt((key['btc'] or {}).get('move_pct'))}")
        if key["unpriced"]:
            out.append("ls_live: no price: " + "; ".join(f"{u['side']} {u['symbol']} ({u['why']})" for u in key["unpriced"]))
        if (week.get("paper") or {}).get("text"):
            out.append(f"ls_live: paper desk, week {week['week']}: {week['paper']['text']}")
    else:
        out.append(f"ls_live: no open week: {week.get('why') or 'see problems'}")
    out.append(f"ls_live: funding of the board's {f['names']} names ({f['names_from']}): {f['fresh']} within "
               f"{f['max_age_days']} days of {f['ref_day']}, {f['stale']} older, {f['none']} none; newest {f['newest']}, "
               f"oldest {f['oldest']}")
    nl = key.get("next_list") or {}
    paper = nl.get("paper") or {}
    if nl.get("late"):
        who = (f"the next daily refresh ({nl['write_at']}) writes it" if nl.get("write_at") else
               f"{(nl.get('waits') or {}).get('text') or 'it waits'}: the first daily refresh after they are writes it")
        out.append(f"ls_live: next list {nl['week']} LATE: not written by its entry close of {nl['entry_date']} "
                   f"({nl['entry_at']}); {who}, a position from that close with each name listed late"
                   + ("; the paper desk holds nothing this week" if paper.get("status") == "missed" else ""))
    elif nl.get("listed"):
        out.append(f"ls_live: next list {nl['week']} written {nl['listed_at'] or ''}, entered at the close of "
                   f"{nl['entry_date']} ({nl['entry_at']})" + (f"; {paper['text']}" if paper.get("text") else ""))
    elif nl:
        wait = nl.get("waits") or {}
        out.append(f"ls_live: next list {nl['week']} not written yet, {wait.get('text') or 'nothing it waits for is missing'}"
                   f"; written by {nl['listed_by']}; entered at the close of {nl['entry_date']} ({nl['entry_at']})")
    out += [f"ls_live: PROBLEM {p}" for p in key.get("problems") or []]
    return out


def fmt(value):
    return "n/a" if value is None else f"{value:+.2f}%"


def main(argv=None, now=None, paths=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--push", action="store_true", help="put the key on GitHub as the dashboard's ls_live.json")
    ap.add_argument("--dry-run", action="store_true", help="print the key; write and push nothing")
    a = ap.parse_args(argv)
    paths = {**PATHS, **(paths or {})}
    now = time.time() if now is None else now
    try:
        key = build(now, paths)
        data = encode(key)
    except Exception as exc:  # noqa: BLE001 - one line, and the exit says it: the scheduler records the tail
        print(f"SUMMARY ls_live: the key was not built: {type(exc).__name__}: {str(exc)[:200]}")
        return 1
    if a.dry_run:
        print(data.decode(), end="")
        print(f"SUMMARY ls_live {key['generated_at']}: dry run, nothing written or pushed")
        return 0
    try:
        write_bytes(paths["key"], data)
    except OSError as exc:
        print(f"SUMMARY ls_live {key['generated_at']}: dashboard/keys/ls_live.json not written: {exc}"[:300])
        return 1
    for line in lines(key):
        print(line[:600])
    result, detail, code = "not asked", "", 0
    if a.push:
        try:
            result, detail = publish(data, f"ls_live {key['generated_at']}", paths["dash"])
        except Exception as exc:  # noqa: BLE001
            result, detail = "failed", f"{type(exc).__name__}: {exc}"
        code = {"pushed": 0, "unchanged": 0, "skipped": 75}.get(result, 2)
        try:
            import recover
            detail = recover.redact(detail)
        except Exception:  # noqa: BLE001 - without recover nothing was pushed with a token either
            pass
    record = {"at": iso(now), "generated_at": key["generated_at"], "week": (key.get("week") or {}).get("week"),
              "push": {"result": result, "detail": detail[:300]}, "exit": code}
    try:
        write_bytes(paths["last"], (json.dumps(record, indent=1) + "\n").encode())
    except OSError as exc:
        print(f"ls_live: ops/ls_live_last.json not written: {exc}"[:200])
    print(f"SUMMARY ls_live {key['generated_at']}: wrote dashboard/keys/ls_live.json; push {result}"
          + (f": {detail}" if detail else "")[:400])
    return code


if __name__ == "__main__":
    sys.exit(main())
