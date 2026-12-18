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
  entry    each name's close on row W+1 in data/panel_xs (intraday_alerts.entry_close), and BTC's the same way.
  prices   data/intraday/marks.json, every USDT perpetual's Binance mark, written by the live daemon every 5 minutes;
           without it the top-100 5-minute store (intraday_alerts.read_marks). Marks older than marks_max_age_min
           (ops/alerts.json, 20) are still shown, with their time, and the key says stale. A mark more than
           mark_sanity_ratio (5) times off both the entry and the last mark the Telegram alerts took for the name this
           week (ops/alerts_state.json, box-local) is another contract, not a move: intraday_alerts.book's own test, so
           a squeeze that builds over the week stays in the averages here as it does in Telegram.
  board    dashboard/keys/ls_board.json: its as_of and file time, its own funding check at the build, the names of its
           universe (universe_names), and the history test of the rule (history.periods).
  funding  for each name of the board's universe, the last funding_rate cell of the data/panel_xs file the board reads
           for it (alt_ls_board.load_xs: the first with a year of closes), read from the end of the file (a few KB a
           name; a name with more than one file has them counted first).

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
  - when the next list is written and entered (late, when the Tuesday refresh did not write it: the next one does,
    after its entry close), and the history test: this rule failed it (alt_ls_board's history, judged by
    research/outside/ALT_LS_PREREG.md's pass rule)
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
  (none)     write dashboard/keys/ls_live.json (recover.py's daily refresh, before the assembler)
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

PATHS = {
    "ledger": os.path.join(ROOT, "results", "ls_ledger.csv"),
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


def funding(board, files):
    """The funding block: how fresh the funding behind the board's names is on the panel now, and at the board's
    build. Also {name: date of its last reading}."""
    names, source = board_names(board)
    seen = {}
    for sym in names:
        path = board_file(files.get(sym) or [])
        seen[sym] = last_dates(path) if path else (None, None)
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


def next_list(weeks, listed, pending, open_w, now):
    """The next list: the pending one (written, not entered yet), else the first Monday whose list is not written and
    whose week has not ended. A Monday's list is written by the first board build that has its row, the daily refresh
    of the Tuesday, and entered at that Tuesday's close. A list that refresh did not write is written by a later one
    (alt_ls_board writes the list of the panel's last Monday whenever the ledger lacks it), after its entry close, and is
    then a position from that close, listed late: late is true and write_at is the refresh that will write it."""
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
    due = refresh_on(t["entry_date"])
    write_at = None if done else due if now < due else refresh_after(now)
    late = write_at is not None and write_at >= t["entry_at"]
    by = (f"the daily refresh at {DAILY_REFRESH} UTC on {t['entry_date']}" if not late else
          f"the next daily refresh, at {DAILY_REFRESH} UTC on {iso(write_at)[:10]}, after the entry close: the "
          f"{t['entry_date']} refresh did not write it")
    return {"week": week, "listed": done, "listed_at": days[0] if days else None,
            "list_day": t["entry_date"], "listed_by": by, "late": late,
            "write_at": iso(write_at) if write_at is not None else None,
            "entry_date": t["entry_date"], "entry_at": iso(t["entry_at"]),
            "longs": [s for side, s in names if side == "long"], "shorts": [s for side, s in names if side == "short"]}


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
    fund, fund_day = funding(board, files)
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
    out["next_list"] = next_list(weeks, listed, pending, open_w, now)
    if open_w is None:
        out["week"] = {"week": None, "status": "none", "why": "results/ls_ledger.csv has no week open at this time"}
        return out
    t = ia.week_times(open_w)
    held = weeks[open_w]
    days = sorted({d for (w, _), d in listed.items() if w == open_w and ia.DAY.match(d or "")})
    out["week"] = {"week": open_w, "status": "open", "entry_date": t["entry_date"], "entry_at": iso(t["entry_at"]),
                   "exit_date": t["exit_date"], "exit_at": iso(t["exit_at"]), "listed_at": days[0] if days else None,
                   "not_positions": late_rows(open_w)}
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
    # the alerts' last accepted mark of each name this week: a mark near it is a move, as intraday_alerts.book takes it
    seen = ia.load_state(paths["alerts_state"]).get("week")
    seen = seen.get("last") if isinstance(seen, dict) and seen.get("week") == open_w else None
    seen = seen if isinstance(seen, dict) else {}
    moves = {"long": [], "short": []}
    for side, sym in held:
        entry, mark = ia.entry_close(files.get(sym, []), t["entry_date"]), prices.get(sym)
        last = seen.get(f"{side} {sym}")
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
        row = {"symbol": sym, "entry": price(entry), "price": price(mark), "price_move_pct": pct(move, NAME_DIGITS),
               "result_pct": pct(result, NAME_DIGITS),
               "vs_btc_pct": pct(move - btc_move, NAME_DIGITS) if move is not None and btc_move is not None else None,
               "fund_date": fund_day[sym] if sym in fund_day else funding_day(files, sym),
               "listed_late": late.get(sym), "why_unpriced": why}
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
    else:
        out.append(f"ls_live: no open week: {week.get('why') or 'see problems'}")
    out.append(f"ls_live: funding of the board's {f['names']} names ({f['names_from']}): {f['fresh']} within "
               f"{f['max_age_days']} days of {f['ref_day']}, {f['stale']} older, {f['none']} none; newest {f['newest']}, "
               f"oldest {f['oldest']}")
    nl = key.get("next_list") or {}
    if nl.get("late"):
        out.append(f"ls_live: next list {nl['week']} LATE: the {nl['list_day']} refresh did not write it; the next daily "
                   f"refresh ({nl['write_at']}) writes it after its entry close of {nl['entry_date']} ({nl['entry_at']})")
    elif nl:
        out.append(f"ls_live: next list {nl['week']} {'written' if nl['listed'] else 'written by ' + nl['listed_by']}, "
                   f"entered at the close of {nl['entry_date']} ({nl['entry_at']})")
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
