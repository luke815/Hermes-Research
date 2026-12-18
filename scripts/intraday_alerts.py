"""Intraday alerts for the long/short list, the paper desk and the risk card: a no-agent Hermes cron job every 15 minutes.

Owner decision of 2026-12-17: what must run nonstop is a plain script with no model in the loop. Hermes posts what
ops/cron/scripts/regime_alerts.sh prints, and that prints only this script's POST lines, so a quiet run posts nothing.
No vendor call: every input is a file already on the box.

Inputs
  marks      data/intraday/marks.json: every USDT perpetual's Binance mark, written by the live daemon at each
             5-minute pull (live_daemon.write_marks). Until the live daemon runs that code, the top-100 5-minute store
             data/intraday/5m/<SYM>USDT_PERP.A.csv is read instead, names older than marks_max_age_min left out.
             Marks older than marks_max_age_min are not used at all: one STALE line, and no position or BTC alert.
  positions  the open week of results/ls_ledger.csv, by alt_ls_board's conventions: week W is a Monday, entered at
             the close of the panel_xs row dated W+1 (entry lag 1) and held HOLD days to the close of row W+1+HOLD.
             Rows are dated by the day their bar opened, so row W+1 closes at W+2 00:00 UTC. A list whose entry close
             has not happened yet is pending: kept in the state file, its moves never alerted. Rows in
             alt_ls_board.LATE are not positions. A row whose listed_at is after W+1 was written after its entry close
             (a refresh that ran late, after an outage say): it is alerted like the others, and each of its lines says
             'listed <day>, after the entry close', since the owner could not have entered at that close. Entry prices
             are row W+1's close in data/panel_xs, from the first file with a year of closes, as alt_ls_board.load_xs
             picks it. They are read once per week and kept in the state file, so panel_xs is read for the book's
             names only, never the universe.
  risk card  dashboard/keys/risk.json (scripts/build_risk.py, each morning), and data/panel.csv btc_price once a day
             for the BTC watch levels.
  paper desk dashboard/keys/desk.json (scripts/desk_run.py, every hour): its alerts block (the open week, each coin's
             weight and entry), the trades of a frozen list, the booked close and the brake. Its weeks run as the
             board's do, so the two meet when the desk's week is the open one; until the desk has booked the entry of a
             new week, an hour or so after that close, its block is of the week before and is not used. The key is not
             read at all while it is missing or over desk_max_age_days old: every line is then as it was without a desk,
             and there is no DESK line. ops/desk.json, ops/desk_refused.json and results/desk_targets say whether a list
             is due and why it is not there.
  LS2 study  the newest results/<day>_ls2_gates.json and _ls2_score.json that verify. They do not need the desk's key.

Lines (thresholds in ops/alerts.json; DEFAULTS below for a missing key)
  ALERT <side> <SYM> <pnl>% since entry <W+1> (last posted <pnl>%; price <move>%)
      The position's P&L since the entry close (the price move with the P&L sign: a short whose price is up 10% is
      -10%) is position_step_pct or more from the P&L last posted for it this week, 0 at entry. Either way: a new
      high, a fall from a posted high and a round trip all post, each time the P&L has moved a whole step from the
      last line. A P&L that hovers posts once; a jump of several steps posts once. Shorts also give the price move.
      While the desk's week is the open one the line ends '1.25% of the paper book, costs 0.16%' (the weight at
      entry, and what the price move makes of the book, funding and trading costs apart), or 'not in the paper book' for
      a name of the board that the desk does not hold. A name that only the desk holds is watched like the others, from
      the desk's entry price. Where the two hold a coin on opposite sides, only the desk's side posts.
  ALERT basket spread <x>% since entry <W+1> (long leg <a>%, short leg <b>%; last posted <x>%)
      Mean price move of the longs minus mean price move of the shorts: the book's P&L, the sum of the two legs,
      each with the P&L sign (a short leg of +2% means the shorts fell 2%). Posts at basket_step_pct from the spread
      last posted, as the positions do. It is the board's list at equal weights, and says so while the desk holds
      another rule's.
  DESK paper trades for tonight's close (<day>, 24:00 UTC), by <what its test said of the rule>: ...
      Once a list, from the run after the desk froze it until its entry close. In percent of the paper book, at most
      TRADES_CHARS long: with more names than fit, each group names its largest and counts the rest.
  DESK paper book entered the list of <Monday> at the <Tuesday> close, by ...: <n> long, <n> short ...
      Instead, for a list no run saw before its close (frozen by the desk's 23:50 run, or the box down then): once, from
      the run after the desk booked the entry until it books the next close.
  DESK paper book <x>% below its peak at live prices | at the <day> close (brake at <y>%)
      Once each at 50, 75 and 100 percent of the way to the brake, again only after a close at a new peak or in a new
      epoch; never while the book holds nothing. Live is an estimate: the booked close, moved by each coin's and BTC's
      price since. The close decides.
  DESK paper book stopped on <day>: ...
      Once a stop, by the brake or by a look at the live record.
  DESK no targets yet, 6 hours to the close: ...
      Once a Tuesday from 18:00 UTC, when a list is due (the desk is on, has a rule and is not stopped) and none is
      frozen. The health check posts the same fault later, as a job that needs repair.
  DESK no paper list was entered at the <Tuesday> close: ...
      Once a week whose list a run on its Monday or Tuesday saw due and which was not frozen, on the first run after its
      close, also when the box was down over it; not when the desk was switched off or stopped since.
  LS2 gates passed | LS2 gates failed: <gate> (<why>) | LS2 verdict: ...
      Once per record. The verdict has each book's t, its weekly mean and the weeks, and what the desk does next.
  ALERT risk state <a> -> <b> (dial <x> -> <y>), card <as_of>  or  ALERT risk dial <x> -> <y> (state <s>), card <as_of>
      The card's state differs from the one last posted, or its dial moved risk_dial_change or more from the dial
      last posted (the vol scalar moves the dial a little every day). The first run records the card and posts
      nothing. The card is daily, so this fires after the morning build.
  WATCH BTC <price> ...; provisional, decided at the close
      Live BTC is past a level at which the card's btc_vs_200d or weekly_band input flips at today's close. Both are
      exact for today's bar: btc_vs_200d >= 0 exactly when the close is at or above the mean of the previous 199
      closes, and the weekly band (regime_tester.risk.weekly_band) does not move with today's close. The state named
      is the card's own rule (risk._state_of) with its five-day hysteresis, the card's other inputs held as they
      were; of those, only funding_pct could move with today's close. Each input posts when live BTC changes side
      from the side last said today (the card's flag at first): a cross, then a 'back' line when price returns to
      the card's side, then a cross again, so the last line always names the side price is on. At most
      watch_max_per_day lines per input a day; the last one says later crossings are not posted. Off until the
      morning build has yesterday's panel row.
  STALE / NOTE / ERROR
      Marks too old or missing; the open week's names that cannot be watched (no live mark, no entry close
      entry_grace_hours after the entry close, or a mark more than mark_sanity_ratio times off both the entry and the
      name's last mark: another contract, or a real jump that size across a gap in the marks, which the script cannot
      tell apart); bad keys in ops/alerts.json; a section that raised. Each at most once every notice_every_hours; an
      unwatched name once a week per reason, and again when it was watched in between and that line is older than
      notice_every_hours.

At most max_lines lines a run: the first max_lines - 1 in order (risk, DESK, LS2, ERROR, STALE, the week's unwatched
names, WATCH, basket, positions by size of move, those of the paper book first, other NOTEs), then '+N more: ...' naming
the rest; those count as posted. Fewer lines when they would not fit one Telegram message (MESSAGE_CHARS).

State: ops/alerts_state.json (box-local, gitignored), written atomically before anything is printed. The week's
record is replaced only when another week opens, so its posts start from zero then; a run that cannot read the
ledger, or reads it without the open week (a checkout rewriting it, say), leaves the record as it was and posts
nothing again. An unreadable state file starts afresh (one repeat at most). What the desk and the study posted is kept
beside it (desk, ls2), so a state file from before 2026-12-18 goes on as it is: nothing it posted is posted again.

Usage: sh scripts/py scripts/intraday_alerts.py [--dry-run]
  'POST <line>' for each line to post, then one 'END ...' line. --dry-run computes and prints without saving. Exit 0,
  also when a section fails (its ERROR line names it); 2 on a usage error. When the state cannot be written nothing
  is posted (it would post again every run) and the last line is 'FAIL regime_alerts: ...' with no END, which the
  wrapper posts as a crash, at most once in six hours.
"""

from __future__ import annotations

import argparse
import csv
import glob
import itertools
import json
import math
import os
import re
import sys
import time
from datetime import date, datetime, timedelta, timezone

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "scripts"))

from alt_ls_board import HOLD, LATE, write_atomic  # noqa: E402

PATHS = {
    "config": os.path.join(ROOT, "ops", "alerts.json"),
    "state": os.path.join(ROOT, "ops", "alerts_state.json"),
    "ledger": os.path.join(ROOT, "results", "ls_ledger.csv"),
    "panel_xs": os.path.join(ROOT, "data", "panel_xs"),
    "panel": os.path.join(ROOT, "data", "panel.csv"),
    "risk": os.path.join(ROOT, "dashboard", "keys", "risk.json"),
    "marks": os.path.join(ROOT, "data", "intraday", "marks.json"),
    "store": os.path.join(ROOT, "data", "intraday", "5m"),
    "desk": os.path.join(ROOT, "dashboard", "keys", "desk.json"),
    "desk_config": os.path.join(ROOT, "ops", "desk.json"),
    "desk_faults": os.path.join(ROOT, "ops", "desk_refused.json"),
    "ls2": os.path.join(ROOT, "dashboard", "keys", "ls2.json"),
    "results": os.path.join(ROOT, "results"),
}
DEFAULTS = {
    "position_step_pct": 10.0,  # per position: P&L points since entry, from the P&L last posted, either way
    "basket_step_pct": 5.0,  # the long minus short spread since entry, the same way
    "risk_dial_change": 0.05,  # dial move, from the dial last posted, that posts without a state change
    "marks_max_age_min": 20.0,  # the live daemon writes every 5 minutes; three missed pulls is stale
    "notice_every_hours": 6.0,  # STALE, NOTE and ERROR repeat at most this often
    "max_lines": 8,  # per run, the last one '+N more' when there are more
    "entry_grace_hours": 8.0,  # after the entry close, before a name with no entry row on the panel is named
    # a mark this many times off both the entry and the name's last mark is another contract (1000PEPE against PEPE is
    # 1000x), not a move. 5, not less: the book is the most extreme momentum names, and a 3x week is possible for them
    "mark_sanity_ratio": 5.0,
    "btc_watch": True,  # the WATCH lines
    "watch_max_per_day": 6,  # WATCH lines per input a day: a whipsaw at the level posts each side change up to this
    "desk_lines": True,  # the DESK and LS2 lines, and what the other lines say of the paper book
    "desk_max_age_days": 2.0,  # an older desk key is not read: every line is then as it is without a desk
}
RISK, DESK, LS2, ERROR, STALE, UNWATCHED, WATCH, BASKET, POSITION, NOTE = range(10)  # line order, for the cap
MESSAGE_CHARS = 3900  # what one run may post: Hermes sends it as one message, and Telegram takes 4096 characters
TRADES_CHARS = 900  # the paper trades: a screen of a phone, and room for the run's other lines beside it
BRAKE_STEPS = (50, 75, 100)  # percent of the way to the paper book's brake
LIST_DUE_HOUR = 18  # UTC on a Tuesday: from then on a paper book without its list is told, six hours before the close
SMALL_TRADE = 0.05  # percent of the book: a name that stays and is brought back to size by less is counted, not named
RULE_WORDS = {"failed_history": "a rule that failed its history test", "not_proven": "a rule that is not proven",
              "on_trial": "a rule on trial", "confirmed": "a rule that passed its live test"}
LS2_BOOKS = {"three": "Three rankings averaged", "funding": "Funding alone"}  # as the page names them
MARKS_FILE = "data/intraday/marks.json"
SUFFIX = re.compile(r"(-USDT-SWAP|-USDT|USDT)$")  # alt_ls_board.load_xs's symbol from a panel_xs file name
DAY = re.compile(r"\d{4}-\d{2}-\d{2}$")


def iso(epoch):
    return datetime.fromtimestamp(epoch, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def add_days(day, n):
    return (date.fromisoformat(day) + timedelta(days=n)).isoformat()


def midnight(day):
    """Epoch seconds of day 00:00 UTC."""
    return datetime.combine(date.fromisoformat(day), datetime.min.time(), timezone.utc).timestamp()


def utc_day(epoch):
    return datetime.fromtimestamp(epoch, timezone.utc).date().isoformat()


def say_day(day):
    """Tue 22 Dec."""
    got = date.fromisoformat(day)
    return f"{got:%a} {got.day} {got:%b}"


def number(value):
    """A finite positive-or-negative float, or None (empty, text, NaN, inf, bool)."""
    if value is None or isinstance(value, bool):
        return None
    try:
        out = float(value)
    except (TypeError, ValueError):
        return None
    return out if math.isfinite(out) else None


def load_config(path):
    """DEFAULTS, overridden by the file's keys. Returns (config, problems): an unknown key or a bad value is a problem
    and its default stands. Keys starting with _ are notes for the reader and are skipped. A missing file is no
    problem: the defaults are the committed values."""
    cfg = dict(DEFAULTS)
    try:
        with open(path) as fh:
            raw = json.load(fh)
    except FileNotFoundError:
        return cfg, []
    except (OSError, ValueError) as exc:
        return cfg, [f"unreadable ({type(exc).__name__}), defaults used"]
    if not isinstance(raw, dict):
        return cfg, ["not a JSON object, defaults used"]
    problems = []
    for key, value in raw.items():
        if key.startswith("_"):
            continue
        if key not in DEFAULTS:
            problems.append(f"unknown key {key} ignored")
            continue
        default = DEFAULTS[key]
        if isinstance(default, bool):
            ok = isinstance(value, bool)
        elif isinstance(default, int):  # max_lines, watch_max_per_day: whole numbers
            ok = isinstance(value, int) and not isinstance(value, bool) and value >= (2 if key == "max_lines" else 1)
        else:  # a JSON number above zero; "15" in quotes is text, and a default used is better than a crash each run
            ok = isinstance(value, (int, float)) and number(value) is not None and value > 0
        if ok:
            cfg[key] = value
        else:
            problems.append(f"{key}={json.dumps(value)} is not valid, {default} used")
    return cfg, problems


def load_state(path):
    try:
        with open(path) as fh:
            state = json.load(fh)
    except (OSError, ValueError):
        return {}
    return state if isinstance(state, dict) else {}


def read_json(path):
    """The file's JSON object, or None when it is missing, unreadable or not an object."""
    try:
        with open(path) as fh:
            blob = json.load(fh)
    except (OSError, ValueError):
        return None
    return blob if isinstance(blob, dict) else None


def notice(state, key, now, cfg):
    """True when notice `key` was not posted in the last notice_every_hours, and records this post."""
    posted = state.setdefault("notices", {})
    last = number(posted.get(key))
    if last is not None and 0 <= now - last < cfg["notice_every_hours"] * 3600:
        return False
    posted[key] = now
    return True


# ---------------------------------------------------------------- the book
def week_times(week):
    """Entry and exit of ledger week W: the closes of rows W+1 and W+1+HOLD, each at the next day's 00:00 UTC."""
    entry_row, exit_row = add_days(week, 1), add_days(week, 1 + HOLD)
    return {"entry_date": entry_row, "entry_at": midnight(add_days(entry_row, 1)),
            "exit_date": exit_row, "exit_at": midnight(add_days(exit_row, 1))}


def read_ledger(path):
    """({week: [(side, symbol), ...]}, {(week, 'side symbol'): listed_at}) from results/ls_ledger.csv, LATE rows left
    out. listed_at is the UTC day the row was written, '' on rows from before the column. Raises when the file is
    missing."""
    with open(path, newline="") as fh:
        rows = list(csv.DictReader(fh))
    weeks, listed = {}, {}
    for r in rows:
        week, side, sym = (r.get("week") or "").strip(), (r.get("side") or "").strip(), (r.get("symbol") or "").strip()
        if not DAY.match(week) or side not in ("long", "short") or not sym:
            continue
        if (week, side, sym) in LATE:  # written after its entry close: kept as a record, never a position
            continue
        weeks.setdefault(week, [])
        if (side, sym) not in weeks[week]:
            weeks[week].append((side, sym))
            listed[(week, f"{side} {sym}")] = (r.get("listed_at") or "").strip()
    return weeks, listed


def pick_weeks(weeks, now):
    """(open week, pending week), the latest of each: open from its entry close to its exit close, pending before its
    entry close. Week W's exit close is week W+7's entry close, so one hands over to the next."""
    open_w = pending = None
    for week in sorted(weeks):
        t = week_times(week)
        if t["entry_at"] <= now < t["exit_at"]:
            open_w = week
        elif now < t["entry_at"]:
            pending = week
    return open_w, pending


def panel_files(panel_dir):
    """{symbol: [file, ...]} in sorted file order, each symbol named as alt_ls_board.load_xs names it. Lists the folder;
    reads no file."""
    out = {}
    try:
        names = sorted(os.listdir(panel_dir))
    except OSError:
        return out
    for name in names:
        if not name.endswith(".csv"):
            continue
        stem = name[:-4]
        sym = SUFFIX.sub("", stem.split("_", 1)[1] if "_" in stem else stem)
        out.setdefault(sym, []).append(os.path.join(panel_dir, name))
    return out


def entry_close(files, day):
    """The close on the row dated `day` in the first of files with a year of closes, or None. load_xs skips a file with
    fewer than 365 closes and the next file for the symbol wins; a date's first row counts, as drop_duplicates keeps."""
    for path in files:
        try:
            with open(path, newline="") as fh:
                reader = csv.DictReader(fh)
                if not {"date", "close"} <= set(reader.fieldnames or []):
                    continue
                count, found, seen = 0, None, set()
                for row in reader:
                    when = (row.get("date") or "")[:10]
                    if when in seen:
                        continue
                    seen.add(when)
                    close = number(row.get("close"))
                    if close is not None:
                        count += 1
                    if when == day:
                        found = close
        except OSError:
            continue
        if count >= 365:
            return found if found is not None and found > 0 else None
    return None


def last_bar(path):
    """(t, close) of the last row of a 5-minute store file (t,o,h,l,c,v), reading its last 4 KB, or None."""
    try:
        with open(path, "rb") as fh:
            fh.seek(0, os.SEEK_END)
            fh.seek(max(0, fh.tell() - 4096))
            tail = fh.read().decode("utf-8", "replace").splitlines()
    except OSError:
        return None
    for line in reversed(tail):
        parts = line.strip().split(",")
        if len(parts) >= 5:
            t, c = number(parts[0]), number(parts[4])
            if t is not None and c is not None and c > 0:
                return int(t), c
    return None


def read_marks(now, cfg, marks_path, store, names):
    """(prices {SYM: mark}, time of the marks, where from). prices is None when there are none.

    marks.json carries one fetched_at for all. The 5-minute store is the fallback for names in the top 100 while the
    live daemon runs code from before marks.json; its row time is the 5-minute floor of the pull, a few minutes early.
    """
    blob = read_json(marks_path)
    if blob is not None:
        at, marks = number(blob.get("fetched_at")), blob.get("marks")
        if at is None or not isinstance(marks, dict):
            return None, None, "data/intraday/marks.json has no fetched_at or marks"
        prices = {str(k): number(v) for k, v in marks.items()}
        return {k: v for k, v in prices.items() if v is not None and v > 0}, at, "data/intraday/marks.json"
    if os.path.exists(marks_path):
        return None, None, "data/intraday/marks.json unreadable"
    bars = {sym: last_bar(os.path.join(store, f"{sym}USDT_PERP.A.csv")) for sym in names}
    bars = {sym: bar for sym, bar in bars.items() if bar}
    if not bars:
        return None, None, "no data/intraday/marks.json and no 5-minute store rows"
    newest = max(t for t, _ in bars.values())
    fresh = {sym: c for sym, (t, c) in bars.items() if now - t <= cfg["marks_max_age_min"] * 60}
    # a name that left the top 100 keeps its old file: left out, it is named as unmarked rather than read as a move.
    # When every row is old, all are returned and the newest one's age makes the run STALE.
    return fresh or {sym: c for sym, (_, c) in bars.items()}, newest, "data/intraday/5m"


def moved(value, was, step):
    """True when value is a whole step or more from was, the value last posted (0 at entry), either way: a fall from a
    posted high posts as well as a new high, and a value hovering at one level posts once."""
    return abs(value - was) >= step - 1e-9


def pct(value):
    return f"{round(value, 1) + 0.0:+.1f}%"  # + 0.0: a short with no move is +0.0%, not -0.0%


def keep_unopened(state, now):
    """No week open in the ledger read: the record stays, so the same week read again (the ledger rewritten by a
    checkout, or read half-written) goes on from what it posted rather than posting it all again."""
    rec = state.get("week")
    if isinstance(rec, dict) and DAY.match(str(rec.get("week"))):
        t = week_times(rec["week"])
        rec["open"] = False
        rec["status"] = (f"closed at the close of {t['exit_date']}" if now >= t["exit_at"]
                         else "kept: the last read of results/ls_ledger.csv had no open week")


def book(state, weeks, listed, now, prices, source, cfg, panel_dir, add, paper=None):
    """The open week's position and basket lines (prices None: nothing alerted, entries still read), the week's record
    in state['week'] and the pending list in state['pending']. source is where the marks came from; paper is
    paper_book(), whose names are watched with the board's while it is of the same week. Returns the marks taken,
    {'short ZRO': mark}."""
    open_w, pending = pick_weeks(weeks, now)
    state["pending"] = None
    if pending:
        t = week_times(pending)
        state["pending"] = {"week": pending, "entry_date": t["entry_date"], "entry_at": iso(t["entry_at"]),
                            "names": [f"{s} {n}" for s, n in weeks[pending]],
                            "status": f"pending: enters at the close of {t['entry_date']} ({iso(t['entry_at'])}); "
                                      "its moves are not alerted before then"}
    if open_w is None:
        keep_unopened(state, now)
        return {}
    t = week_times(open_w)
    rec = state.get("week")
    if not isinstance(rec, dict) or rec.get("week") != open_w:  # another week: its posts start from zero
        rec = {"week": open_w, "entry_date": t["entry_date"], "entry_at": iso(t["entry_at"]),
               "exit_date": t["exit_date"], "exit_at": iso(t["exit_at"]), "entries": {}, "posted": {},
               "basket_posted": None, "last": {}, "unwatched_posted": {}}
    state["week"] = rec
    rec["open"] = True
    rec["status"] = f"open: entered at the close of {t['entry_date']}, exits at the close of {t['exit_date']}"
    board = [f"{s} {n}" for s, n in weeks[open_w]]
    paper = paper if paper and paper["week"] == open_w else None
    legs = paper["legs"] if paper else {}
    held = board + [key for key in legs if key not in board]  # a name that only the paper book holds is watched too
    late = {}  # listed after the entry row's day: written after the entry close, which the owner could not trade
    for key in held:
        day = listed.get((open_w, key)) or ""
        if DAY.match(day) and day > t["entry_date"]:
            late[key] = day
    rec["late"] = late
    missing = [key for key in held if key not in rec["entries"]]
    if missing:  # once per name per week: the panel_xs files of the book's names only
        files = panel_files(panel_dir)
        for key in missing:
            close = entry_close(files.get(key.split(" ", 1)[1], []), t["entry_date"]) if key in board else None
            if close is None and key in legs:  # the price the desk booked its entry at
                close = legs[key][1]
            if close is not None:
                rec["entries"][key] = close
    if prices is None:
        return {}
    since = f"since entry {t['entry_date']}"
    step, ratio_max = cfg["position_step_pct"], cfg["mark_sanity_ratio"]
    posted, seen = rec.setdefault("posted", {}), rec.setdefault("last", {})
    moves, unwatched = {}, {}
    for key in held:
        side, sym = key.split(" ", 1)
        entry, mark = rec["entries"].get(key), prices.get(sym)
        if entry is None:
            if now - t["entry_at"] >= cfg["entry_grace_hours"] * 3600:
                unwatched[key] = f"no {t['entry_date']} close on the panel"
            continue
        if mark is None:
            # the top-100 store stands in until the live daemon writes marks.json: there a missing name is only
            # outside the top 100 by open interest, not off Binance
            unwatched[key] = "no live mark" if source == MARKS_FILE else "not in the top-100 5-minute store"
            continue
        # near the last mark, so a squeeze that builds over the week is never taken for another contract, or near the
        # entry, so one bad mark that was accepted does not lock the name out once the true mark is back; a switch of
        # contract is a jump of 10x or more from both
        last = number((seen.get(key) or {}).get("mark"))
        refs = [entry] + ([last] if last is not None and last > 0 else [])
        if not any(1 / ratio_max <= mark / ref <= ratio_max for ref in refs):
            unwatched[key] = "live mark far from the entry" + (" and the last one" if len(refs) > 1 else "") + \
                             ", another contract or a real jump"
            continue
        moves[key] = (mark / entry - 1) * 100
        pnl = moves[key] if side == "long" else 0.0 - moves[key]
        seen[key] = {"entry": entry, "mark": mark, "pnl_pct": round(pnl, 2), "at": iso(now)}
        if key not in legs and f"{'short' if side == 'long' else 'long'} {sym}" in legs:
            continue  # another rule's list can hold the coin the other way: one move, one line, and it is the paper book's
        was = number(posted.get(key))
        if moved(pnl, was or 0.0, step):
            posted[key] = round(pnl, 4)
            notes = ([f"last posted {pct(was)}"] if was is not None else []) + \
                    ([f"price {pct(moves[key])}"] if side == "short" else []) + \
                    ([f"listed {late[key]}, after the entry close"] if key in late else []) + \
                    ([paper_note(key, mark, legs)] if paper else [])
            add(POSITION, f"ALERT {side} {sym} {pct(pnl)} {since}" + (f" ({'; '.join(notes)})" if notes else ""),
                f"{side} {sym} {pnl:+.0f}%",
                # at the cap the names outside the paper book are cut before those in it
                (1e9 if paper and key not in legs else 0.0) - abs(pnl - (was or 0.0)))
    rec["unwatched"] = unwatched
    longs = [moves[k] for k in board if k in moves and k.startswith("long ")]
    shorts = [moves[k] for k in board if k in moves and k.startswith("short ")]
    if longs and shorts:
        long_leg, short_leg = sum(longs) / len(longs), 0.0 - sum(shorts) / len(shorts)  # each with the P&L sign
        spread = long_leg + short_leg  # the mean long move minus the mean short move
        marked = len(longs) + len(shorts)
        rec["basket_last"] = {"spread_pct": round(spread, 2), "long_leg_pct": round(long_leg, 2),
                              "short_leg_pct": round(short_leg, 2), "names": marked, "at": iso(now)}
        was = number(rec.get("basket_posted"))
        if moved(spread, was or 0.0, cfg["basket_step_pct"]):
            rec["basket_posted"] = round(spread, 4)
            lates = sorted(late[k] for k in board if k in moves and k in late)
            notes = [f"long leg {pct(long_leg)}, short leg {pct(short_leg)}"] + \
                    ([f"last posted {pct(was)}"] if was is not None else []) + \
                    ([f"{marked} of {len(board)} names marked"] if marked < len(board) else []) + \
                    ([f"listed {lates[-1]}, after the entry close"] if lates else []) + \
                    (["the board's list, not the paper book"] if paper and paper["rule"] != "ALT_LS" else [])
            add(BASKET, f"ALERT basket spread {pct(spread)} {since} ({'; '.join(notes)})", f"basket {spread:+.0f}%",
                -abs(spread - (was or 0.0)))
    # {name: {reason: when it was last said}}. A name watched again forgets the lines older than notice_every_hours, so
    # losing its mark later is said again, and a mark that comes and goes posts at most once in that time
    said, recent = rec["unwatched_posted"], now - cfg["notice_every_hours"] * 3600
    for key in moves:
        said[key] = {why: when for why, when in said.get(key, {}).items() if when > recent}
    new = [key for key, why in unwatched.items() if why not in said.get(key, {})]
    if new:
        reasons = {}
        for key in new:
            said.setdefault(key, {})[unwatched[key]] = now
            reasons.setdefault(unwatched[key], []).append(key)
        # ahead of the position lines, and its names in the '+N more' text too: it posts once a week for a reason, and
        # a cap that cut it would leave the names unsaid for the week
        add(UNWATCHED, f"NOTE week {open_w} not watched: " + "; ".join(f"{', '.join(keys)} ({why})"
                                                                     for why, keys in reasons.items()),
            f"not watched: {', '.join(new)}")
    return {key: seen[key]["mark"] for key in moves}


# ---------------------------------------------------------------- the paper desk
def read_desk(path, now, cfg):
    """(the desk's page key, what the state says of it). The key is None while there is none, and once what it shows is
    over desk_max_age_days old: the last close booked, or before the first one the writing, as the page counts it."""
    key = read_json(path)
    if key is None:
        return None, "not used: dashboard/keys/desk.json missing or unreadable"
    as_of, written = key.get("as_of"), key.get("written_at")
    shown = f"the {as_of} close" if as_of else f"nothing booked yet, written {written}"
    at = midnight(add_days(as_of, 1)) if as_of else datetime.fromisoformat(written.replace("Z", "+00:00")).timestamp()
    if now - at > cfg["desk_max_age_days"] * 86400:
        return None, f"not used: {shown}, over {cfg['desk_max_age_days']:g} days ago"
    return key, f"used: {shown}"


def paper_book(key):
    """The open paper book for the position lines, {week, rule, legs: {'short ZRO': (percent of the book, entry price)}},
    or None while the desk holds nothing."""
    alerts = (key or {}).get("alerts") or {}
    if not DAY.match(str(alerts.get("week"))):
        return None
    return {"week": alerts["week"], "rule": key.get("rule"),
            "legs": {f"{leg['side']} {leg['symbol']}": (float(leg["weight_pct"]), float(leg["entry"]))
                     for leg in alerts.get("legs") or []}}


def paper_note(key, mark, legs):
    """What a position line says of the paper book: the weight at entry, and what the price move makes of the book."""
    if key not in legs:
        return "not in the paper book"
    weight, entry = legs[key]
    made = weight * (mark / entry - 1) * (1 if key.startswith("long ") else -1)
    return f"{weight:.2f}% of the paper book, {'costs' if made < 0 else 'adds'} {abs(made):.2f}%"


def desk_steps(state, key, now, marks, btc, p, add):
    """The DESK lines as steps of their own, so that one that fails does not hold back the others. state['desk'] keeps what
    was said: the stop, the Monday of the trades and of the late list, the Monday whose list is due, and the brake steps with
    the close they were said on. Each is kept only once its line is made, so a line that cannot be made stays due."""
    rec, planned = state["desk"], key.get("planned") or {}
    stopped, week = (key.get("live") or {}).get("stopped"), planned.get("week")
    held = (key.get("alerts") or {}).get("week")

    def stop():
        """By the brake, or by a look at the live record: either ends the book, and only the owner starts it again."""
        which = f"{stopped}, epoch {key.get('epoch')}"
        if stopped and rec.get("stopped") != which:
            said = str(key.get("status_text") or f"Stopped on {say_day(stopped)}.")
            said = said[0].lower() + said[1:].replace("Only you can", "Only the owner can")
            add(DESK, f"DESK paper book {said}", "paper book stopped", -3)
            rec["stopped"] = which

    def brake():
        """Not for a book that holds nothing: after a restart the key still has the stopped record's drawdown."""
        if not stopped and key.get("positions"):
            brake_line(rec, key, live_drawdown(key, marks, btc, now, p["panel_xs"]), add)

    def trades():
        """Once a list, from its freeze to its entry close. A stopped book's way out has trades and no list: stop() tells it.
        A list that no pass saw before its close (frozen by the 23:50 run, say) is told as entered, once the desk has booked
        its entry and until it books the next close."""
        if week and rec.get("trades") != week and now < midnight(add_days(planned["for_close"], 1)):
            add(DESK, trades_line(planned), "paper trades", -1)
            rec["trades"] = week
        elif held and not week and not stopped and rec.get("trades") != held and key.get("as_of") == key.get("entry_date"):
            add(DESK, entered_line(key), "paper trades", -1)
            rec["trades"] = held

    def late():
        """Once a Tuesday, from LIST_DUE_HOUR on, when a list is due and none is frozen."""
        today = utc_day(now)
        monday, left = add_days(today, -1), midnight(add_days(today, 1)) - now
        if date.fromisoformat(today).weekday() != 1 or left > (24 - LIST_DUE_HOUR) * 3600 or rec.get("no_list") == monday:
            return
        if stopped or week == monday or os.path.exists(os.path.join(p["results"], "desk_targets", f"{monday}.json")):
            return
        if not list_due(read_json(p["desk_config"]), read_json(p["ls2"])):
            return
        faults, hours = read_json(p["desk_faults"]) or {}, round(left / 3600)
        # what the desk's last run says is in the way, in the words it left for the health check, without what a script
        # it ran printed (after the first '; ')
        why = "; ".join(str(faults[name].get("why")).split("at 24:00 UTC: ")[-1].split("; ")[0]
                        for name in ("list", "config", "score_record", "book") if isinstance(faults.get(name), dict))
        hours = f"{hours} hours" if hours > 1 else "1 hour" if hours else "under 1 hour"
        add(DESK, f"DESK no targets yet, {hours} to the close: without a list by 24:00 UTC the paper book holds nothing this "
                  f"week" + (f". Why: {why[:200]}" if why else ""), "no paper targets", -2)
        rec["no_list"] = monday

    def missed():
        """Once a list that was due and was not frozen, on the first pass after its entry close: the book holds nothing that
        week (section 16), and before its first list the desk has no record to count it in. Due is what a pass on the
        Monday or the Tuesday saw (a list due, the book not stopped), kept in rec['due'] so that a box down over the close
        still says it when it is back; a desk switched off or stopped since says nothing."""
        today, config, study = utc_day(now), read_json(p["desk_config"]), read_json(p["ls2"])
        due, day = rec.get("due"), date.fromisoformat(today).weekday()
        if due and now >= midnight(add_days(due, 2)):
            frozen = due in (week, held) or os.path.exists(os.path.join(p["results"], "desk_targets", f"{due}.json"))
            if not (stopped or frozen) and list_due(config, study):
                add(DESK, f"DESK no paper list was entered at the {say_day(add_days(due, 1))} close: the paper book holds "
                          f"nothing this week, and the next list is entered at the {say_day(add_days(due, 8))} close at the "
                          "earliest", "paper week missed", -2)
            del rec["due"]
        if day <= 1 and not stopped and list_due(config, study):
            rec["due"] = add_days(today, -day)
    return stop, brake, trades, late, missed


def entered_line(key):
    """A list entered at its close whose trades no pass told: what the paper book holds now, from the desk's key."""
    sides = [row.get("side") for row in key.get("positions") or []]
    hedge = number((key.get("exposure") or {}).get("btc_hedge_pct"))
    return (f"DESK paper book entered the list of {say_day(key['alerts']['week'])} at the {say_day(key['entry_date'])} close"
            + (f", by {RULE_WORDS[key.get('label')]}" if key.get("label") in RULE_WORDS else "")
            + f": {sides.count('long')} long, {sides.count('short')} short"
            + (f", BTC hedge {'long' if hedge > 0 else 'short'} {abs(hedge):.2f}% of the paper book" if hedge else "")
            + ". Its trades were not posted before that close; all of them are on the Desk tab")


def list_due(config, study):
    """Whether a Tuesday should bring a list: the desk is switched on and there is a rule to hold, LS2's once it is scored
    (research/outside/LS2_PREREG.md, section 15). With a config that cannot be read no list comes, so it counts as due."""
    config, study = config or {}, study or {}
    rule = study.get("held_by_desk") if study.get("stage") == "scored" else config.get("first_rule", "not read")
    return config.get("enabled") is not False and rule is not None


def live_drawdown(key, marks, btc, now, panel_dir):
    """(percent below the peak at the live marks, coins that had one, coins held), or None: nothing held, no marks, or the
    exit close has passed and the desk has not booked it yet.

    The book since its last booked close: each coin's size at that close, in percent of the book, times its move since, and
    the BTC hedge the same way. A coin without a mark stays at its last price, as the desk carries it. The day's funding is
    left out, and the hedge while the panel has no BTC close of that day; the booked close has both."""
    rows, size, alerts = key.get("positions") or [], key.get("exposure") or {}, key.get("alerts") or {}
    if not rows or not marks or now >= midnight(add_days(key["exit_date"], 1)):
        return None
    parts = [r["weight_pct"] * r["mark"] / r["entry"] for r in rows]
    scale, made, found = (size["long_pct"] + size["short_pct"]) / sum(parts), 0.0, 0
    for row, part in zip(rows, parts):
        mark = marks.get(f"{row['side']} {row['symbol']}")
        if mark is not None:
            found += 1
            made += (1 if row["side"] == "long" else -1) * part * scale * (mark / row["mark"] - 1)
    if not found:
        return None
    hedge = number(size.get("btc_hedge_pct")) or 0.0
    close = entry_close([os.path.join(panel_dir, "binance_BTCUSDT.csv")], key["as_of"]) if hedge and btc else None
    if close:
        made += hedge * (btc / close - 1)
    return max(0.0, 100 * (1 - alerts["index_last_close"] * (1 + made / 100) / alerts["peak_index"])), found, len(rows)


def brake_line(rec, key, live, add):
    """DESK paper book <x>% below its peak: once each at BRAKE_STEPS of the way to the brake, at live prices or at the booked
    close, whichever gets there first; a jump over two steps is one line. A close at a new peak, or a new epoch, starts them
    over. Only a close stops the desk, and that has its own line."""
    booked, brake = (number((key.get("book") or {}).get(name)) for name in ("drawdown_pct", "brake_pct"))
    rec["live"] = {"drawdown_pct": round(live[0], 2), "marked": live[1], "held": live[2]} if live else None
    if not brake or booked is None:
        return
    said = rec.get("brake") if isinstance(rec.get("brake"), dict) else {}
    nav = key.get("nav") or {}
    top, peak = max(((x, day) for day, x in zip(nav.get("date") or [], nav.get("index") or []) if x is not None),
                    default=(0.0, ""))
    peak = peak if top > 100 else ""  # an epoch starts at 100, before its first day: no close has been above that yet
    said = {"epoch": key.get("epoch"), "said": {step: day for step, day in (said.get("said") or {}).items()
                                               if said.get("epoch") == key.get("epoch") and peak <= day}}
    rec["brake"] = said
    at_live, at_close = (max((step for step in BRAKE_STEPS if down is not None and down >= step * brake / 100 - 1e-9),
                             default=0) for down in (live[0] if live else None, booked))
    step = max(at_live, at_close)
    if not step or str(step) in said["said"]:
        return
    said["said"].update({str(s): key["as_of"] for s in BRAKE_STEPS if s <= step})
    down = live[0] if at_live == step else booked
    down = f"DESK paper book {math.floor(down * 10 + 1e-6) / 10:.1f}% below its peak"  # cut, so 9.96 is not a 10.0
    if at_live < step:
        text = f"{down} at the {say_day(key['as_of'])} close (brake at {brake:g}%)"
    elif step < 100:
        text = f"{down} at live prices (brake at {brake:g}%, decided at the daily close)"
    else:
        text = (f"{down} at live prices, past the brake at {brake:g}%: if the day closes there, the whole book leaves at the "
                "next close")
    if at_live == step and live[1] < live[2]:
        text += f"; {live[1]} of {live[2]} coins have a live price"
    add(DESK, text, "paper book below its peak", -2)


def trades_line(planned):
    """The paper trades of a frozen list in words: what comes in, what goes out, what is resized, the BTC hedge, and what of
    the list is left out. Cut to fewer names a group until it fits TRADES_CHARS; the Desk tab has them all."""
    groups = {"buy": [], "sell short": [], "close long": [], "cover short": [], "trim": [], "top up": []}
    hedge, small = None, 0
    for trade in planned.get("trades") or []:
        name, was, to = trade["symbol"], number(trade.get("from_pct")) or 0.0, number(trade.get("to_pct")) or 0.0
        if name == "BTC":
            hedge = to  # a new epoch closes the old hedge first and then enters its own: the last one stands
            continue
        stays = was * to > 0
        if was and not stays:
            groups["close long" if was > 0 else "cover short"].append((-abs(was), name))
        if to and not stays:
            groups["buy" if to > 0 else "sell short"].append((-abs(to), name))
        if stays and abs(to - was) < SMALL_TRADE:
            small += 1
        elif stays:
            groups["trim" if abs(to) < abs(was) else "top up"].append((-abs(to), f"{'long' if to > 0 else 'short'} {name}"))

    def words(what, rows, most):
        rows = sorted(rows, key=lambda row: row[0])  # the largest first, the list's order among equals
        shown = rows[:most]
        if what in ("close long", "cover short"):
            said = ", ".join(name for _, name in shown)
        else:
            said = []
            for size, same in itertools.groupby(shown, key=lambda row: f"{-row[0]:.2f}%"):
                names = [name for _, name in same]
                said.append(", ".join(names) + (f" to {size}" if what in ("trim", "top up") else
                                                f" {size}{' each' if len(names) > 1 else ''}"))
            said = ", ".join(said)
        return f"{what} {said}" + (f" and {len(rows) - len(shown)} more" if len(rows) > len(shown) else "")

    def some(rows, most):
        names = [str(row.get("symbol")) for row in rows]
        return ", ".join(names[:most]) + (f" and {len(names) - most} more" if len(names) > most else "")

    start = f"DESK paper trades for tonight's close ({say_day(planned['for_close'])}, 24:00 UTC)"
    if planned.get("label") in RULE_WORDS:
        start += f", by {RULE_WORDS[planned['label']]}"
    lost = planned.get("lost") or []
    left = [row for row in planned.get("dropped") or [] if row.get("symbol") not in {one.get("symbol") for one in lost}]
    for most in (100, 12, 8, 5, 3, 2, 1):
        said = [words(what, rows, most) for what, rows in groups.items() if rows]
        said += [f"{small} kept name{'s' if small > 1 else ''} moved by under {SMALL_TRADE}%"] if small else []
        said += [f"BTC hedge {'long' if hedge > 0 else 'short'} {abs(hedge):.2f}%" if hedge else "no BTC hedge"] \
            if hedge is not None else []
        line = f"{start}: {'; '.join(said) or 'nothing to trade'}. Percent of the paper book."
        line += f" On the list, not traded: {some(left, min(most, 8))}." if left else ""
        line += f" Kept out by missing daily bars: {some(lost, min(most, 8))}." if lost else ""
        line += " All of them: Desk tab." if any(len(rows) > most for rows in groups.values()) else ""
        if len(line) <= TRADES_CHARS:
            break
    return line


# ---------------------------------------------------------------- the LS2 study
def study_lines(state, results, add):
    """The LS2 lines, once per record: the gates, and then the one verdict. Read from the newest record of scripts/ls2_run.py
    in results/ that verifies, as the desk and the page do; a record that does not is left to the health check, and looked
    at again on the next pass, since its line in the ledger is written a moment after the file."""
    from regime_tester.results_io import verify_result

    for name, words in (("score", verdict_line), ("gates", gates_line)):  # a score makes its gates old news
        found = sorted(glob.glob(os.path.join(results, f"*_ls2_{name}.json")))
        if not found:
            continue
        record, said = read_json(found[-1]) or {}, state.setdefault("ls2", {})
        which = f"{os.path.basename(found[-1])} {str((record.get('provenance') or {}).get('payload_sha256'))[:16]}"
        if said.get(name) != which and not verify_result(found[-1], root=os.path.dirname(results)):
            line = words(record, os.path.basename(found[-1])[:10])  # first: a record it cannot read stays due
            said[name] = which
            add(LS2, line, f"LS2 {name}")
        return


def gates_line(record, day):
    gates = record["gates"]
    if record.get("passed") is True:
        return f"LS2 gates passed: all {len(gates)}, over {record['weeks']} weeks. The study is scored once, on a later night"
    bad = [f"{one['name']} ({one['detail']})" for one in gates if one.get("ok") is False]
    return f"LS2 gates failed: {'; '.join(bad)[:400]}. Nothing is scored, and the paper desk keeps its rule"


def verdict_line(record, day):
    """Percent of one side, as the study counts. t as the record has it: its decimals keep it on its side of the bar."""
    said = [f"{LS2_BOOKS.get(one['id'], one['id'])} {one['verdict']}, {one['mean_pct']:+.3g}% a week, t {one['t']:g}"
            for one in record["books"]]
    held = record.get("held_by_desk")
    verdict = next((one["verdict"] for one in record["books"] if one["id"] == held), None)
    then = (f"The paper desk's next list is by {LS2_BOOKS.get(held, held)}, labelled "
            f"{'on trial' if verdict == 'PASS' else 'not proven'}" if held
            else "The paper desk takes no new list; a list it holds runs to its exit")
    return (f"LS2 verdict: {'; '.join(said)}. Scored once, on {day}, over {record['weeks']} weeks; a pass needs a t "
            f"of {record['bar']:g} and four more conditions. Means are percent of one side, after costs. {then}")


# ---------------------------------------------------------------- the risk card
def risk_lines(state, card, cfg):
    """The ALERT risk line, or none. The baseline in state['risk'] is the card last posted (the first card seen is
    recorded unposted), so small daily dial moves add up to a post once they reach risk_dial_change."""
    name, dial = card.get("state"), number(card.get("dial"))
    if not isinstance(name, str) or dial is None:
        raise ValueError("dashboard/keys/risk.json has no state or dial")
    now_card = {"state": name, "dial": dial, "as_of": card.get("as_of")}
    base = state.get("risk")
    if not isinstance(base, dict) or not isinstance(base.get("state"), str) or number(base.get("dial")) is None:
        state["risk"] = now_card
        return []
    was = number(base["dial"])
    if name != base["state"]:
        line = f"ALERT risk state {base['state']} -> {name} (dial {was:.2f} -> {dial:.2f}), card {card.get('as_of')}"
    elif abs(dial - was) >= cfg["risk_dial_change"] - 1e-9:
        line = f"ALERT risk dial {was:.2f} -> {dial:.2f} (state {name}), card {card.get('as_of')}"
    else:
        return []
    state["risk"] = now_card
    return [line]


def watch_levels(close, as_of):
    """The levels today's close is judged against: (levels, None), or (None, why).

    close is data/panel.csv btc_price as risk_card.load_panel reads it (UTC index, no missing BTC rows). Today's row is
    the one after the card's as_of, and both rules read rows, not calendar days: btc_vs_200d = close / mean(last 200
    rows, today's included) - 1, so it is >= 0 exactly when the close is at least sum(previous 199) / 199; the weekly
    band at today's row does not depend on today's close, so a placeholder close reads it exactly.
    """
    import pandas as pd
    from regime_tester.risk import weekly_band

    close = close.dropna().astype(float)
    if close.empty:
        return None, "data/panel.csv has no btc_price"
    last = close.index[-1]
    if last.date().isoformat() != as_of:
        return None, f"data/panel.csv ends {last.date().isoformat()}, the card is for {as_of}"
    if len(close) < 200:
        return None, "fewer than 200 BTC closes"
    today = last + pd.Timedelta(days=1)
    s199 = float(close.iloc[-199:].sum())
    band = weekly_band(pd.concat([close, pd.Series([float(close.iloc[-1])], index=[today])])).loc[today]
    if not (math.isfinite(band["lo"]) and math.isfinite(band["hi"])):
        return None, "no weekly band for today"
    return {"date": today.date().isoformat(), "s199": s199, "sma200_level": s199 / 199,
            "band_lo": float(band["lo"]), "band_hi": float(band["hi"])}, None


def at_price(price, levels):
    """The two inputs today's close at `price` would give: btc_vs_200d as risk.readings computes it, and the weekly
    position and distance as risk.weekly_position does."""
    lo, hi = levels["band_lo"], levels["band_hi"]
    v200 = (price / ((levels["s199"] + price) / 200) - 1) * 100
    position = "above" if price > hi else "below" if price < lo else "inside"
    edge = hi if price >= hi else lo
    return {"btc_vs_200d": v200, "weekly_position": position, "weekly_distance": (price / edge - 1) * 100}


def state_at(card, reading, day):
    """(state the rule names, state the card would show after the five-day hysteresis) for today's row."""
    from regime_tester.risk import HYSTERESIS_DAYS, _state_of

    inputs = {i.get("name"): i for i in card.get("inputs") or [] if isinstance(i, dict)}

    def value(name):
        item = inputs.get(name) or {}
        return number(item.get("value")) if item.get("available") else None

    # breadth None and no oi_flush or cascade, as build_card walks it; vol_expanding needs price both above and below
    # the 200-day, so of the held inputs only funding_pct (crowded blocks risk_on_trend) can matter
    row = dict(reading, funding_pct=value("funding_pct"), rv_pct=value("rv_pct"))
    proposed, current = _state_of(row, None), card.get("state")
    since = card.get("changed_on")
    held = None
    if isinstance(since, str) and DAY.match(since):  # the walk's current_since: the day the state last changed
        held = (date.fromisoformat(day) - date.fromisoformat(since)).days
    released = held is None or held >= HYSTERESIS_DAYS or proposed == "defensive_after_capitulation"
    return proposed, (proposed if proposed == current or released else current), held


def watch(state, card, btc, now, cfg, panel_path, add):
    """WATCH lines for the card's btc_vs_200d and weekly_band inputs at live BTC. The levels are computed once a day
    and kept in state['watch']; while there are none (no panel file, or no row for yesterday) each run tries again."""
    as_of = card.get("as_of")
    today = utc_day(now)
    if not isinstance(as_of, str) or not DAY.match(as_of) or add_days(as_of, 1) != today:
        state["watch"] = {"date": today, "off": f"the card is for {as_of}; today's levels need the panel's "
                                                 f"{add_days(today, -1)} row, which the morning build adds"}
        return
    if btc is None:  # stale or no marks: the STALE line says so; the levels wait for a price to compare
        return
    rec = state.get("watch")
    if not isinstance(rec, dict) or rec.get("date") != today or rec.get("card_as_of") != as_of or not rec.get("levels"):
        from regime_tester.risk_card import load_panel

        try:
            levels, why = watch_levels(load_panel(panel_path)["btc_price"], as_of)
        except FileNotFoundError:  # the hourly job reports the panel; the state says why the watch is off
            levels, why = None, "data/panel.csv missing"
        rec = {"date": today, "card_as_of": as_of, "levels": levels, "off": why, "said": {}, "lines": {}}
        state["watch"] = rec
    levels = rec.get("levels")
    if not levels:
        return
    flags = {i.get("name"): i.get("flag") for i in card.get("inputs") or [] if isinstance(i, dict)}
    reading = at_price(btc, levels)
    proposed, would, held = state_at(card, reading, today)
    current = card.get("state")
    if would != current:
        result = f"risk state would be {would} (now {current})"
    elif proposed != current:
        result = f"risk state stays {current} (hysteresis, {held} of 5 days)"
    else:
        result = f"risk state stays {current}"
    lo, hi, level = levels["band_lo"], levels["band_hi"], levels["sma200_level"]
    live = {"btc_vs_200d": "above" if reading["btc_vs_200d"] >= 0 else "below",
            "weekly_band": reading["weekly_position"]}
    where = {"btc_vs_200d": lambda f: f"{f} its 200-day level {level:,.0f}",
             "weekly_band": lambda f: f"{f} the weekly band {lo:,.0f}-{hi:,.0f}"}
    rec["last"] = {"btc": btc, **live, "would": would}
    # the side last said for each input, the card's own flag until a line goes out: each change of side posts, so in
    # a whipsaw at the level the last line names the side price is on, up to watch_max_per_day lines an input
    said, count = rec.setdefault("said", {}), rec.setdefault("lines", {})
    most = cfg["watch_max_per_day"]
    for rule in ("btc_vs_200d", "weekly_band"):
        was = flags.get(rule)
        if was not in ("above", "inside", "below"):
            continue  # unavailable on the card: nothing to flip
        flag, n = live[rule], count.get(rule, 0)
        if flag == said.get(rule, was) or n >= most:
            continue
        said[rule], count[rule] = flag, n + 1
        tail = f"; last {rule} WATCH today ({most} of {most}), later crossings not posted" if n + 1 == most else ""
        if flag != was:
            add(WATCH, f"WATCH BTC {btc:,.0f} {where[rule](flag)}: {rule} {was} -> {flag} if it closes there on "
                       f"{today}; {result}; provisional, decided at the close{tail}", f"BTC {rule} {flag}")
        else:
            add(WATCH, f"WATCH BTC {btc:,.0f} back {where[rule](was)}: no {rule} flip if it closes there on {today}; "
                       f"{result}; provisional, decided at the close{tail}", f"BTC back {rule} {was}")


# ---------------------------------------------------------------- one run
def cap(items, max_lines):
    """The lines in order; past max_lines, the first max_lines - 1 and '+N more: ...' naming the rest. Fewer when they would
    not fit one Telegram message."""
    items = sorted(items, key=lambda item: (item[0], item[1]))
    for most in range(max_lines, 1, -1):
        lines = [item[2] for item in items]
        if len(items) > most:
            rest = items[most - 1:]
            more = f"+{len(rest)} more: " + ", ".join(item[3] for item in rest)
            lines = lines[:most - 1] + [more if len(more) <= 300 else more[:297] + "..."]
        if sum(len(line) + 1 for line in lines) <= MESSAGE_CHARS:
            break
    return lines


def run(now, paths=None, save=True):
    """One pass. Returns (lines to post, state, saved): saved is True, False for a dry run, or the error text when the
    state file could not be written."""
    p = {**PATHS, **(paths or {})}
    cfg, problems = load_config(p["config"])
    state = load_state(p["state"])
    items = []

    def add(order, text, short=None, rank=0.0):
        items.append((order, rank, text, short or text.split(":")[0][:60]))

    def guarded(section, step):
        try:
            return step()
        except Exception as exc:  # noqa: BLE001 - one broken input must not silence the other alerts
            if notice(state, f"error {section}", now, cfg):
                said = str(exc).replace(ROOT + os.sep, "")  # repo paths short, as the other lines name them
                add(ERROR, f"ERROR regime_alerts {section}: {type(exc).__name__}: {said}"[:300], f"error {section}")
            return None

    if problems and notice(state, "config", now, cfg):
        add(NOTE, "NOTE ops/alerts.json: " + "; ".join(problems), "ops/alerts.json")

    def ledger():
        try:
            return read_ledger(p["ledger"])
        except FileNotFoundError:
            if notice(state, "ledger", now, cfg):
                add(NOTE, "NOTE position alerts off: results/ls_ledger.csv missing", "no ledger")
            return None
    # None when the ledger could not be read: the book is skipped and the week's record kept as it is, so one run
    # during a checkout (or a decode error) does not reset what was posted and post it all again the run after
    weeks, listed = guarded("ledger", ledger) or (None, {})

    def desk():
        rec = state.setdefault("desk", {})
        rec["live"] = None
        key, rec["key"] = read_desk(p["desk"], now, cfg)
        return key, paper_book(key)
    desk_key, paper = (guarded("desk", desk) if cfg["desk_lines"] else None) or (None, None)
    if paper and weeks is not None:
        weeks.setdefault(paper["week"], [])  # the desk can hold a list in a week for which the board has none
    open_w = None if weeks is None else pick_weeks(weeks, now)[0]
    names = {sym for _, sym in (weeks or {}).get(open_w, [])} | {"BTC"}
    if paper and paper["week"] == open_w:
        names |= {key.split(" ", 1)[1] for key in paper["legs"]}

    def marks():
        prices, at, source = read_marks(now, cfg, p["marks"], p["store"], sorted(names))
        age = None if at is None else (now - at) / 60
        fresh = prices is not None and age is not None and age <= cfg["marks_max_age_min"]
        state["marks"] = {"source": source, "as_of": None if at is None else iso(at),
                          "age_min": None if age is None else round(age, 1), "fresh": fresh}
        if fresh:
            return prices
        if notice(state, "stale_marks", now, cfg):
            if prices is None:
                line = f"STALE no live marks ({source}): no position or BTC alerts until the live daemon writes them"
            else:
                line = (f"STALE live marks {age:.0f} min old ({source}, {iso(at)}): no position or BTC alerts until "
                        "they are fresh")
            add(STALE, line, "marks stale")
        return None
    prices, taken = guarded("marks", marks), None
    if weeks is not None:
        source = (state.get("marks") or {}).get("source")
        taken = guarded("book", lambda: book(state, weeks, listed, now, prices, source, cfg, p["panel_xs"], add, paper))
    if desk_key is not None:
        for step in desk_steps(state, desk_key, now, taken, (prices or {}).get("BTC"), p, add):
            guarded(f"desk {step.__name__}", step)
    if cfg["desk_lines"]:
        guarded("ls2", lambda: study_lines(state, p["results"], add))

    def risk():
        card = read_json(p["risk"])
        if card is None:
            if notice(state, "risk_key", now, cfg):
                add(NOTE, "NOTE risk alerts off: dashboard/keys/risk.json missing or unreadable", "no risk key")
            return None
        for line in risk_lines(state, card, cfg):
            add(RISK, line, "risk " + str(card.get("state")))
        return card
    card = guarded("risk", risk)
    if card is not None and cfg["btc_watch"]:
        guarded("watch", lambda: watch(state, card, (prices or {}).get("BTC"), now, cfg, p["panel"], add))
    state["updated_at"] = iso(now)
    lines = cap(items, cfg["max_lines"])
    if not save:
        return lines, state, False
    try:
        write_atomic(p["state"], lambda fh: json.dump(state, fh, indent=1, sort_keys=True))
    except OSError as exc:
        # without exc's file name: it is write_atomic's temp name, which holds the process id, and the wrapper posts a
        # crash line again only when its text changed or six hours have passed
        said = f"[Errno {exc.errno}] {exc.strerror}" if exc.strerror else str(exc)
        return lines, state, f"{type(exc).__name__}: {said}"
    return lines, state, True


def summary(state):
    week, pending, marks, risk = (state.get(k) or {} for k in ("week", "pending", "marks", "risk"))
    open_w = week.get("week") if week.get("open") else None  # a closed week's record is kept, not open
    return (f"week={open_w or 'none'} pending={pending.get('week') or 'none'} "
            f"marks_age_min={marks.get('age_min')} risk={risk.get('state')}")


def main(argv=None):
    ap = argparse.ArgumentParser(description="Intraday alerts: positions, basket, paper desk, LS2, risk card, BTC watch.")
    ap.add_argument("--dry-run", action="store_true", help="compute and print, save no state")
    a = ap.parse_args(argv)  # exits 2 on a usage error
    lines, state, saved = run(time.time(), save=not a.dry_run)
    if not a.dry_run and saved is not True:
        # posting without the record would post the same lines every 15 minutes; they stay due until it is written
        print(f"FAIL regime_alerts: ops/alerts_state.json not written ({saved}); nothing posted, alerts held")
        return 0
    for line in lines:
        print("POST " + line)
    print(f"END regime_alerts lines={len(lines)} {summary(state)}" + (" dry-run" if a.dry_run else ""))
    return 0


if __name__ == "__main__":
    sys.exit(main())
