"""Intraday alerts for the long/short book and the risk card: a no-agent Hermes cron job every 15 minutes.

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
             alt_ls_board.LATE are not positions. Entry prices are row W+1's close in data/panel_xs, from the first
             file with a year of closes, as alt_ls_board.load_xs picks it. They are read once per week and kept in the
             state file, so panel_xs is read for the book's names only, never the universe.
  risk card  dashboard/keys/risk.json (scripts/build_risk.py, each morning), and data/panel.csv btc_price once a day
             for the BTC watch levels.

Lines (thresholds in ops/alerts.json; DEFAULTS below for a missing key)
  ALERT <side> <SYM> <move>% since entry <W+1> (step <k>)
      The side-adjusted move since entry, the P&L sign (a short whose price is up 10% is -10%), went past the next
      position_step_pct step beyond the furthest step already posted on that side of zero this week. Dedupe key: week,
      side, symbol, step. A move back inside a step posts nothing; a jump over several steps posts the furthest once.
  ALERT basket spread <x>% since entry <W+1> (...)
      Mean price move of the longs minus mean price move of the shorts (the book's P&L), past the next
      basket_step_pct step, same dedupe.
  ALERT risk state <a> -> <b> (dial <x> -> <y>), card <as_of>  or  ALERT risk dial <x> -> <y> (state <s>), card <as_of>
      The card's state differs from the one last posted, or its dial moved risk_dial_change or more from the dial
      last posted (the vol scalar moves the dial a little every day). The first run records the card and posts
      nothing. The card is daily, so this fires after the morning build.
  WATCH BTC <price> ...; provisional, decided at the close
      Live BTC is past a level at which the card's btc_vs_200d or weekly_band input flips at today's close. Both are
      exact for today's bar: btc_vs_200d >= 0 exactly when the close is at or above the mean of the previous 199
      closes, and the weekly band (regime_tester.risk.weekly_band) does not move with today's close. The state named
      is the card's own rule (risk._state_of) with its five-day hysteresis, the card's other inputs held as they
      were; of those, only funding_pct could move with today's close. Dedupe key: the day, the input, its new flag;
      one 'back' line when price returns to the card's side. Off until the morning build has yesterday's panel row.
  STALE / NOTE / ERROR
      Marks too old or missing; the open week's names that cannot be watched (no live mark, no entry close
      entry_grace_hours after the entry close, or a mark more than mark_sanity_ratio times off the entry: another
      contract); bad keys in ops/alerts.json; a section that raised. Each at most once every notice_every_hours; the
      week's unwatched names once per week.

At most max_lines lines a run: the first max_lines - 1 in order (risk, ERROR, STALE, WATCH, basket, positions by
size of move, NOTE), then '+N more: ...' naming the rest; those count as posted.

State: ops/alerts_state.json (box-local, gitignored), written atomically before anything is printed. A new open week
replaces the week's record, so its steps start from zero. An unreadable state file starts afresh (one repeat at most).

Usage: sh scripts/py scripts/intraday_alerts.py [--dry-run]
  'POST <line>' for each line to post, then one 'END ...' line. --dry-run computes and prints without saving. Exit 0,
  also when a section fails (its ERROR line names it); 2 on a usage error. When the state cannot be written nothing
  is posted (it would post again every run) and the last line is 'FAIL regime_alerts: ...' with no END, which the
  wrapper posts as a crash, at most once in six hours.
"""

from __future__ import annotations

import argparse
import csv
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
}
DEFAULTS = {
    "position_step_pct": 10.0,  # per position: each further step of the side-adjusted move since entry
    "basket_step_pct": 5.0,  # the long minus short spread since entry
    "risk_dial_change": 0.05,  # dial move, from the dial last posted, that posts without a state change
    "marks_max_age_min": 20.0,  # the live daemon writes every 5 minutes; three missed pulls is stale
    "notice_every_hours": 6.0,  # STALE, NOTE and ERROR repeat at most this often
    "max_lines": 8,  # per run, the last one '+N more' when there are more
    "entry_grace_hours": 8.0,  # after the entry close, before a name with no entry row on the panel is named
    "mark_sanity_ratio": 3.0,  # a mark this many times off the entry is another contract, not a move
    "btc_watch": True,  # the WATCH lines
}
RISK, ERROR, STALE, WATCH, BASKET, POSITION, NOTE = range(7)  # line order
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
        elif key == "max_lines":
            ok = isinstance(value, int) and not isinstance(value, bool) and value >= 2
        else:
            ok = number(value) is not None and value > 0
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
    """{week: [(side, symbol), ...]} from results/ls_ledger.csv, LATE rows left out. Raises when the file is missing."""
    with open(path, newline="") as fh:
        rows = list(csv.DictReader(fh))
    weeks = {}
    for r in rows:
        week, side, sym = (r.get("week") or "").strip(), (r.get("side") or "").strip(), (r.get("symbol") or "").strip()
        if not DAY.match(week) or side not in ("long", "short") or not sym:
            continue
        if (week, side, sym) in LATE:  # written after its entry close: kept as a record, never a position
            continue
        weeks.setdefault(week, [])
        if (side, sym) not in weeks[week]:
            weeks[week].append((side, sym))
    return weeks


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


def steps_of(value, step):
    """Whole steps of `value` toward zero: +12.4 at 10 is +1, -23 is -2, +9.9 is 0."""
    whole = math.floor(abs(value) / step + 1e-9)
    return whole if value >= 0 else -whole


def crossed(rec, level):
    """rec {'up': n, 'down': n} holds the furthest step posted on each side of zero. True, and recorded, when level
    goes past it."""
    if level > 0 and level > rec.get("up", 0):
        rec["up"] = level
        return True
    if level < 0 and -level > rec.get("down", 0):
        rec["down"] = -level
        return True
    return False


def pct(value):
    return f"{value:+.1f}%"


def step_label(level, step):
    return f"{level * step:+g}%"


def book(state, weeks, now, prices, cfg, panel_dir, add):
    """The open week's position and basket lines (prices None: nothing alerted, entries still read), the week's record
    in state['week'] and the pending list in state['pending']."""
    open_w, pending = pick_weeks(weeks, now)
    state["pending"] = None
    if pending:
        t = week_times(pending)
        state["pending"] = {"week": pending, "entry_date": t["entry_date"], "entry_at": iso(t["entry_at"]),
                            "names": [f"{s} {n}" for s, n in weeks[pending]],
                            "status": f"pending: enters at the close of {t['entry_date']} ({iso(t['entry_at'])}); "
                                      "its moves are not alerted before then"}
    if open_w is None:
        state["week"] = None
        return
    t = week_times(open_w)
    rec = state.get("week")
    if not isinstance(rec, dict) or rec.get("week") != open_w:  # a new week: its steps start from zero
        rec = {"week": open_w, "entry_date": t["entry_date"], "entry_at": iso(t["entry_at"]),
               "exit_date": t["exit_date"], "exit_at": iso(t["exit_at"]), "entries": {}, "steps": {}, "basket": {},
               "unwatched_posted": []}
    state["week"] = rec
    rec["status"] = f"open: entered at the close of {t['entry_date']}, exits at the close of {t['exit_date']}"
    held = [f"{s} {n}" for s, n in weeks[open_w]]
    missing = [key for key in held if key not in rec["entries"]]
    if missing:  # once per name per week: the panel_xs files of the book's names only
        files = panel_files(panel_dir)
        for key in missing:
            close = entry_close(files.get(key.split(" ", 1)[1], []), t["entry_date"])
            if close is not None:
                rec["entries"][key] = close
    if prices is None:
        return
    moves, unwatched, last = {}, {}, {}
    for key in held:
        side, sym = key.split(" ", 1)
        entry, mark = rec["entries"].get(key), prices.get(sym)
        if entry is None:
            if now - t["entry_at"] >= cfg["entry_grace_hours"] * 3600:
                unwatched[key] = f"no {t['entry_date']} close on the panel"
            continue
        if mark is None:
            unwatched[key] = "no live mark"
            continue
        ratio = mark / entry
        if not 1 / cfg["mark_sanity_ratio"] <= ratio <= cfg["mark_sanity_ratio"]:
            unwatched[key] = "live mark far from the entry, another contract"
            continue
        moves[key] = (ratio - 1) * 100
        pnl = moves[key] if side == "long" else -moves[key]
        last[key] = {"entry": entry, "mark": mark, "pnl_pct": round(pnl, 2)}
        level = steps_of(pnl, cfg["position_step_pct"])
        if crossed(rec["steps"].setdefault(key, {"up": 0, "down": 0}), level):
            price = f", price {pct(moves[key])}" if side == "short" else ""
            add(POSITION, f"ALERT {side} {sym} {pct(pnl)} since entry {t['entry_date']} "
                          f"(step {step_label(level, cfg['position_step_pct'])}{price})",
                f"{side} {sym} {pnl:+.0f}%", -abs(pnl))
    rec["last"], rec["unwatched"] = last, unwatched
    longs = [m for k, m in moves.items() if k.startswith("long ")]
    shorts = [m for k, m in moves.items() if k.startswith("short ")]
    if longs and shorts:
        lm, sm = sum(longs) / len(longs), sum(shorts) / len(shorts)
        spread = lm - sm
        rec["basket_last"] = {"spread_pct": round(spread, 2), "longs_pct": round(lm, 2), "shorts_pct": round(sm, 2),
                              "names": len(longs) + len(shorts)}
        level = steps_of(spread, cfg["basket_step_pct"])
        if crossed(rec.setdefault("basket", {}), level):
            marked = len(longs) + len(shorts)
            part = f"; {marked} of {len(held)} names marked" if marked < len(held) else ""
            add(BASKET, f"ALERT basket spread {pct(spread)} since entry {t['entry_date']} (step "
                        f"{step_label(level, cfg['basket_step_pct'])}; longs {pct(lm)}, shorts {pct(sm)}{part})",
                f"basket {spread:+.0f}%")
    new = [key for key in unwatched if key not in rec["unwatched_posted"]]
    if new:
        rec["unwatched_posted"] += new
        reasons = {}
        for key in new:
            reasons.setdefault(unwatched[key], []).append(key)
        add(NOTE, f"NOTE week {open_w} not watched: " + "; ".join(f"{', '.join(keys)} ({why})"
                                                                for why, keys in reasons.items()),
            f"week {open_w} not watched")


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
    and kept in state['watch']."""
    as_of = card.get("as_of")
    today = utc_day(now)
    if not isinstance(as_of, str) or not DAY.match(as_of) or add_days(as_of, 1) != today:
        state["watch"] = {"date": today, "off": f"the card is for {as_of}; today's levels need the panel's "
                                                 f"{add_days(today, -1)} row, which the morning build adds"}
        return
    if btc is None:  # stale or no marks: the STALE line says so; the levels wait for a price to compare
        return
    rec = state.get("watch")
    if not isinstance(rec, dict) or rec.get("date") != today or rec.get("card_as_of") != as_of or "levels" not in rec:
        from regime_tester.risk_card import load_panel

        try:
            levels, why = watch_levels(load_panel(panel_path)["btc_price"], as_of)
        except FileNotFoundError:  # the hourly job reports the panel; the state says why the watch is off
            levels, why = None, "data/panel.csv missing"
        rec = {"date": today, "card_as_of": as_of, "levels": levels, "off": why, "posted": []}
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
    posted = rec.setdefault("posted", [])
    for rule in ("btc_vs_200d", "weekly_band"):
        was = flags.get(rule)
        if was not in ("above", "inside", "below"):
            continue  # unavailable on the card: nothing to flip
        flag = live[rule]
        if flag != was:
            key = f"{rule} {flag}"
            if key not in posted:
                posted.append(key)
                add(WATCH, f"WATCH BTC {btc:,.0f} {where[rule](flag)}: {rule} {was} -> {flag} if it closes there on "
                           f"{today}; {result}; provisional, decided at the close", f"BTC {rule} {flag}")
        elif any(k.startswith(rule + " ") for k in posted) and f"{rule} {was}" not in posted:
            posted.append(f"{rule} {was}")
            add(WATCH, f"WATCH BTC {btc:,.0f} back {where[rule](was)}: no {rule} flip if it closes there on {today}; "
                       f"{result}; provisional, decided at the close", f"BTC back {rule} {was}")


# ---------------------------------------------------------------- one run
def cap(items, max_lines):
    """The lines in order; past max_lines, the first max_lines - 1 and '+N more: ...' naming the rest."""
    items = sorted(items, key=lambda item: (item[0], item[1]))
    if len(items) <= max_lines:
        return [item[2] for item in items]
    rest = items[max_lines - 1:]
    more = f"+{len(rest)} more: " + ", ".join(item[3] for item in rest)
    return [item[2] for item in items[:max_lines - 1]] + [more if len(more) <= 300 else more[:297] + "..."]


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
            return {}
    weeks = guarded("ledger", ledger) or {}
    open_w, _ = pick_weeks(weeks, now)
    names = sorted({sym for _, sym in weeks.get(open_w, [])} | {"BTC"})

    def marks():
        prices, at, source = read_marks(now, cfg, p["marks"], p["store"], names)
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
    prices = guarded("marks", marks)
    guarded("book", lambda: book(state, weeks, now, prices, cfg, p["panel_xs"], add))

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
        return lines, state, f"{type(exc).__name__}: {exc}"
    return lines, state, True


def summary(state):
    week, pending, marks, risk = (state.get(k) or {} for k in ("week", "pending", "marks", "risk"))
    return (f"week={week.get('week') or 'none'} pending={pending.get('week') or 'none'} "
            f"marks_age_min={marks.get('age_min')} risk={risk.get('state')}")


def main(argv=None):
    ap = argparse.ArgumentParser(description="Intraday alerts: positions, basket, risk card, BTC watch.")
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
