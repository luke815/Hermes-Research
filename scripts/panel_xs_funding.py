"""Extend funding_rate on the live Binance files of data/panel_xs, from each file's last funding day through yesterday.

Why: the 2026-12-17 audit found the long/short board's fund_pct the same for every name on the 2026-12-07, 2026-12-14
and 2026-12-16 lists, and fund_bps_day null on every row. The code says why: no committed writer has added funding to
an existing data/panel_xs row since the A1 swap of 2026-11-20. panel_append (append_panel_xs.py), the only daily
writer, stores kline columns; refill_panel_xs.py adds kline rows; listed_pull adds funding only to a file that has no
funding_rate column; the funding_sum daemon writes a name's data/funding_sum file once and never again, and
a1_rewrite.py, which copied those sums into the panel, was a one-off. So, by the code, most readings end around
2026-11-18; scripts/probe_panel_xs_funding.py reads the files and says where each one ends.

What it writes: a UTC day's funding as the sum of that day's settlements (funding_rate, a fraction per day), with
funding_count and funding_interval_hours beside it, the quantity A1 put in the panel: regime_tester.panel_integrity.
sum_funding over Binance /fapi/v1/fundingRate, as scripts/funding_sum.py reads it. Only into a row that already has
the date, so no row is ever added (a row with a date but no close would stop panel_append from writing that day's
bar; a day without a row is written by the run after panel_append adds it), and only into an empty funding_rate cell:
a saved day is never rewritten. Only whole days: the ask runs one day past the window, and a day counts only when a
settlement after it came back and every settlement of it has a rate, so a page the vendor cut short or a blank rate
never leaves a part-day sum in a cell that is then never rewritten. Days up to yesterday; today's settlements are not
all in. An empty row up to HOLE_DAYS before the last saved funding day (refill_panel_xs adds rows behind it) is asked
for with the name's next new day.

Before a cell dated up to 2026-12-17 (alt_ls_board.FUND_CUT_DATE) is filled, its date goes into
ops/panel_xs_funding_filled.json. The long/short board hides those cells from the weeks before the owner's decision of
that day, so past weeks keep the funding they had.

Guard, per name, as the N10 producer (scripts/laevitas_refresh.py) guards a series. The window starts OVERLAP days
before the last saved funding day (earlier when fewer than MIN_OVERLAP saved days lie in those days), and on the
saved days the vendor's sums must equal the saved values (within ABS_TOL or REL_TOL) on at least AGREE of at least
MIN_OVERLAP days. That catches a units change, a different quantity, or a vendor that revised its history. A page
that fails writes nothing for that name, the name is printed with the reason, and the run exits 3. A name with fewer
than MIN_OVERLAP saved funding days has nothing to check a page against: it is not written and is counted (no_base).

A refused name stands refused in ops/panel_xs_funding_refused.json until a run asks it again and its page passes.
Every run exits 3 while one stands, also a run that waits for panel_append or stops before reaching the name. The
scheduler's health check reads only the previous hour's record, so a clean exit from such a run would post the
refusal as cleared and, an hour later, as new again.

Most liquid names first (30-day median volume_usd), so the board's universe fills in the first run; a name whose call
failed goes behind every name that failed on fewer runs in a row (ops/panel_xs_funding_failing.json), so names that
always fail are asked last and never keep the others from being asked. One that failed on STUCK_AFTER runs in a row is
reported as refused, by name, until a call for it works. Resumable: no new name is started after --max-seconds, and the
budget saying stop or BREAK_AFTER errors in a row end the run (exit 75); the next run starts from each file's new last
funding day. A window spans at most SPAN days, so a name far behind closes over a few runs. The files written are
declared to data_guard by name, in batches.

It waits (exit 75, nothing read or asked) until ops/panel_append_state.json says yesterday is done, as
refill_panel_xs does: panel_append rewrites the same files with no lock between them.

Record: results/<date>_xs_funding.json through write_result, merged across the day's runs (each run that wrote,
refused, failed or stopped is in runs); a run that found every name current writes no record.

Usage: sh scripts/py scripts/panel_xs_funding.py [--max-seconds N] [--dry-run]
  --dry-run       read the files and print what would be asked for; no call, no write, no record
  --max-seconds   start no new name after N seconds
Prints a line per refused or failed name, then one SUMMARY line, last.
Exit 0: every name asked was written or is current. 75: waiting for panel_append, stopped early, or a call failed
(run it again). 3: a guard refused a name's page, or its call failed on STUCK_AFTER runs in a row, in this run or an
earlier one that no run has passed since (post the REFUSED lines; do not pull by hand). 1: data_guard refused the
declaration, the record could not be written, or ops/panel_xs_funding_filled.json could not be read or was lost.
"""

import argparse
import json
import os
import sys
import time
from datetime import date, datetime, timedelta, timezone
from urllib.parse import quote

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import append_panel_xs as ap  # noqa: E402  (also puts the box's user site on the path, for pandas)
import data_guard  # noqa: E402
import rate_budget  # noqa: E402
from alt_ls_board import FUND_CUT_DATE, FUND_FILLED, filled_note_lost  # noqa: E402  (the board reads what this job filled)
from funding_sum import _hours  # noqa: E402  (the settlement interval from the prints, as A1 stored it)
from rate_budget import BudgetStop  # noqa: E402
from refill_panel_xs import append_done  # noqa: E402

import pandas as pd  # noqa: E402

from regime_tester.panel_integrity import sum_funding  # noqa: E402

URL = "https://fapi.binance.com/fapi/v1/fundingRate"
OVERLAP = 14  # days before the last saved funding day that are asked for again and must agree with what is saved
MIN_OVERLAP = 5  # saved days the guard needs inside the window before it trusts a page
AGREE = 0.8  # share of the overlap days that must agree
ABS_TOL, REL_TOL = 1e-7, 1e-3  # 1e-7 is 0.001 bp a day; the same settlements summed again agree to float noise
# An empty row this many days before the last saved one is asked for with the name's next new day. 45 and not more: a
# day that never settles stays empty, and 45 days of hourly settlements before the new days still fit in MAX_PAGES
HOLE_DAYS = 45
SPAN = 120  # days one window covers at most; a name far behind on hourly settlements closes over a few runs
LIMIT = 1000  # settlements asked for per page, the endpoint's documented most
# A page shorter than this is the last one. scripts/funding_sum.py found the endpoint answering 500 rows when 1000
# were asked, so a page of 500 to 999 rows may be cut short and the next page is asked for
PAGE_MIN = 500
MAX_PAGES = 4  # pages per name per run; the days after the last whole one are asked for by the next run
REFUSED_STATE = os.path.join(ROOT, "ops", "panel_xs_funding_refused.json")  # box state, gitignored
FAILING_STATE = os.path.join(ROOT, "ops", "panel_xs_funding_failing.json")  # {symbol: runs in a row it failed on}
BREAK_AFTER = 3  # fetch errors in a row that end the run: the vendor is refusing, not one name
STUCK_AFTER = 24  # failed runs in a row, about a day, after which a name is reported like a refusal
GUARD_EXIT = 3
DAY_MS = 86_400_000
COLUMNS = ("funding_rate", "funding_count", "funding_interval_hours")
REASON = "panel_xs_funding: funding_rate on rows that had none, daily sum of settlements"
SHOW = 10  # refused and failed names printed one per line; the rest are counted
# Values read back as written, so a rewrite changes only the cells it fills. pandas 3 does this by default and warns
# on the argument, and a warning on stderr would push the SUMMARY line out of the scheduler's 300-character tail.
ROUND_TRIP = {} if int(pd.__version__.split(".")[0]) >= 3 else {"float_precision": "round_trip"}


class Refused(Exception):
    """The vendor's page failed the guard for one name, so nothing is written for it."""


def _ms(day):
    return int(datetime.fromisoformat(day).replace(tzinfo=timezone.utc).timestamp() * 1000)


def _day(day, delta):
    return (date.fromisoformat(day) + timedelta(days=delta)).isoformat()


def _utc_day(stamp):
    return datetime.fromtimestamp(stamp / 1000, timezone.utc).strftime("%Y-%m-%d")


def read_frame(path):
    """The file as stored, every value read back as written (round trip), dates as YYYY-MM-DD strings."""
    frame = pd.read_csv(path, **ROUND_TRIP)
    if "date" not in frame.columns:
        raise ValueError(f"no date column in {os.path.basename(path)}")
    frame["date"] = frame["date"].astype(str).str.slice(0, 10)
    return frame


def plan(symbol, yesterday):
    """What one name needs: None when it is current, else a dict with the window, the saved days and why.

    saved is {date: funding_rate} for every non-empty cell. need is the rows after the last saved funding day, up to
    the window's end, whose funding_rate is empty; an empty row before that day is filled too when the name is asked
    (the window reaches back to it, at most HOLE_DAYS), but does not cause an ask on its own (a day the contract did
    not settle would otherwise be asked for every hour). A name with fewer than MIN_OVERLAP saved days gets no window
    (no_base).
    """
    path = ap.path_for(symbol)
    if not os.path.exists(path):
        return {"symbol": symbol, "skip": "no file"}
    # three columns only: this reads every live file every hour, and write_funding reads the whole file again
    frame = pd.read_csv(path, usecols=lambda c: c in ("date", "funding_rate", "volume_usd"), **ROUND_TRIP)
    if "date" not in frame.columns:
        raise ValueError(f"no date column in {os.path.basename(path)}")
    frame["date"] = frame["date"].astype(str).str.slice(0, 10)
    funding = frame["funding_rate"] if "funding_rate" in frame.columns else pd.Series(float("nan"), index=frame.index)
    has = funding.notna()
    saved = dict(zip(frame.loc[has, "date"], funding[has].astype(float)))
    vol = frame["volume_usd"].dropna().tail(30).median() if "volume_usd" in frame.columns else float("nan")
    out = {"symbol": symbol, "path": path, "vol30": 0.0 if pd.isna(vol) else float(vol), "saved": saved}
    if len(saved) < MIN_OVERLAP:
        empty = int((~has & (frame["date"] <= yesterday)).sum())
        return {**out, "skip": "no_base", "detail": f"{len(saved)} saved funding days, {MIN_OVERLAP} needed",
                "empty": empty} if empty else None
    last = max(saved)
    days = sorted(saved)
    reach = days[-MIN_OVERLAP]
    # rows refill_panel_xs added behind the last funding day: without them in the window they would stay empty for good
    hole = frame.loc[~has & (frame["date"] < last) & (frame["date"] >= _day(last, -HOLE_DAYS)), "date"].min()
    # OVERLAP days back, or back to the MIN_OVERLAP-th latest saved day when the saved days are sparse, or to the
    # oldest such row, but never so far that the window cannot reach 30 days past the last saved one
    start = max(min(_day(last, -OVERLAP), reach, last if pd.isna(hole) else hole), _day(last, -(SPAN - 30)))
    end = min(yesterday, _day(start, SPAN - 1))
    need = frame.loc[~has & (frame["date"] > last) & (frame["date"] <= end), "date"].tolist()
    if not need:
        return None
    return {**out, "last": last, "start": start, "end": end, "need": need}


def fetch_prints(symbol, start, end, getter):
    """(settlements, newest stamp seen, days with a blank rate) from start 00:00 UTC through the last millisecond of
    the day after end.

    Paged forward by startTime: the endpoint answers the oldest rows from startTime first. The day after end is
    asked for so that end itself can be shown whole (whole_through). Paging stops on an empty page, a page shorter
    than PAGE_MIN, a page that reaches the end, or after MAX_PAGES; whatever stopped it, only the days before the
    newest settlement's day are used. A blank rate is left out of the settlements (a blank is not a zero), as
    funding_sum leaves it out, but its stamp still counts as seen and its day is returned: that day's sum would miss
    one. A body that is not a list of settlements is refused: it is not something to sum.
    """
    lo, hi = _ms(start), _ms(_day(end, 1)) + DAY_MS - 1
    prints, newest, blank = [], None, set()
    for _page in range(MAX_PAGES):
        url = f"{URL}?symbol={quote(symbol, safe='')}&startTime={lo}&endTime={hi}&limit={LIMIT}"
        rows = json.loads(getter(url, timeout=30))
        if not isinstance(rows, list):
            raise Refused("the response is not a list of settlements")
        stamps = []
        for row in rows:
            try:
                stamp = int(row["fundingTime"])
                rate = row.get("fundingRate")
                value = None if rate in (None, "") else float(rate)
            except (KeyError, TypeError, ValueError, AttributeError):
                raise Refused("a settlement has no fundingTime or a rate that is not a number") from None
            if not lo <= stamp <= hi:
                continue
            stamps.append(stamp)
            if value is None:
                blank.add(_utc_day(stamp))
            else:
                prints.append((stamp, value))
        if stamps:
            newest = max(stamps) if newest is None else max(newest, max(stamps))
        if len(rows) < PAGE_MIN or not stamps or max(stamps) >= hi:
            break
        lo = max(stamps) + 1
    return prints, newest, blank


def day_sums(prints, blank):
    """{day: funding_rate, funding_count, funding_interval_hours} for the days without a blank rate.

    The interval is the smallest gap between the day's own settlements, so the days before a contract moved from 8 to
    4 hours keep 8; a day with one settlement takes the window's."""
    window = _hours(prints, 8)
    by_day = {}
    for stamp, rate in prints:
        by_day.setdefault(_utc_day(stamp), []).append((stamp, rate))
    return {day: {**got, "funding_interval_hours": _hours(by_day[day], window)}
            for day, got in sum_funding(prints, window).items() if day not in blank}


def whole_through(newest):
    """The last UTC day known to be whole: the day before the newest settlement's day, or None with no settlement.

    A page cut short ends inside a day, and that day's sum would be a part of it. Pages run oldest first, so every
    day before the newest settlement's day came back whole."""
    if newest is None:
        return None
    return _day(_utc_day(newest), -1)


def _agrees(a, b):
    diff = abs(a - b)
    return diff <= ABS_TOL or diff <= REL_TOL * max(abs(a), abs(b))


def check_page(sums, saved, start, end):
    """(overlap days, days that disagree) when the page passes the guard, else Refused with the reason."""
    if not sums:
        raise Refused(f"no settlement in {start}..{end}")
    both = sorted(d for d in sums if d in saved)
    if len(both) < MIN_OVERLAP:
        raise Refused(f"{len(both)} days overlap the saved funding, {MIN_OVERLAP} needed")
    differ = [d for d in both if not _agrees(sums[d]["funding_rate"], saved[d])]
    if len(both) - len(differ) < AGREE * len(both):
        d = differ[0]
        raise Refused(f"{len(both) - len(differ)} of {len(both)} overlap days agree with the saved funding, "
                      f"{AGREE:.0%} needed (first: {d} saved {saved[d]:.8f} vendor {sums[d]['funding_rate']:.8f})")
    return both, differ


def write_funding(path, sums, yesterday, filled):
    """Put each day's sum into the row of that date whose funding_rate is empty. Returns the dates written.

    The file is read again here, after the call, so a row added since the plan is seen and nothing else in the
    file changes: no row is added or dropped, no filled cell is replaced, and funding_count and
    funding_interval_hours are set only where they are empty too. The dates go into filled first (note_filled): a run
    that ends in between leaves a noted cell empty, never a filled cell unnoted.
    """
    frame = read_frame(path)
    for col in COLUMNS:
        if col not in frame.columns:
            frame[col] = float("nan")
    rows = frame.index[frame["funding_rate"].isna() & frame["date"].isin(sums) & (frame["date"] <= yesterday)]
    if not len(rows):
        return []
    note_filled(filled, os.path.basename(path), frame.loc[rows, "date"])
    for i in rows:
        got = sums[frame.at[i, "date"]]
        for col in COLUMNS:
            if pd.isna(frame.at[i, col]):
                frame.at[i, col] = got[col]
    data_guard.write_atomic(path, lambda handle: frame.to_csv(handle, index=False))
    return sorted(frame.loc[rows, "date"])


def load_filled():
    """{panel file name: the dates up to FUND_CUT_DATE this job filled}; {} before the first fill. A file that cannot be
    read ends the run: writing on would lose which cells the board's past weeks must not read. So does one that is gone
    although a record says it was begun: started again from empty, it would hide that."""
    try:
        with open(FUND_FILLED) as fh:
            return dict(json.load(fh))
    except FileNotFoundError:
        lost = filled_note_lost(FUND_FILLED)
        if lost:
            raise SystemExit(f"panel_xs_funding: ops/panel_xs_funding_filled.json is {lost}; nothing asked or "
                             "written") from None
        return {}
    except (OSError, ValueError, TypeError) as exc:
        raise SystemExit(f"panel_xs_funding: ops/panel_xs_funding_filled.json unreadable ({type(exc).__name__}), "
                         "nothing asked or written")


def note_filled(filled, name, dates):
    """Add the dates up to FUND_CUT_DATE to the panel file's entry in FUND_FILLED. Raises OSError when it cannot be
    written, so the cells are not filled either."""
    had = filled.get(name, [])
    got = sorted({*had, *(d for d in dates if d <= FUND_CUT_DATE)})
    if got != had:
        save_state(FUND_FILLED, {**filled, name: got})
        filled[name] = got


def load_state(path, kind):
    """The {symbol: value} state file's entries whose value is a kind; {} when there is none or it is unreadable."""
    try:
        with open(path) as fh:
            got = json.load(fh)
    except (OSError, ValueError):
        return {}
    return {s: v for s, v in got.items() if isinstance(v, kind)} if isinstance(got, dict) else {}


def load_refused():
    """Names refused that no run has passed since, as {symbol: {"why", "since"}}."""
    return load_state(REFUSED_STATE, dict)


def save_state(path, standing):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = f"{path}.{os.getpid()}.tmp"
    with open(tmp, "w") as fh:
        json.dump(standing, fh, indent=1, sort_keys=True)
        fh.flush()
        os.fsync(fh.fileno())
    os.replace(tmp, path)


def still_refused(earlier, todo, passed, refused, day):
    """The refusals that stand after a run: this run's, and earlier ones the run did not pass.

    An earlier refusal goes once its name passes the guard, or no longer needs asking (current, no file, not live).
    One the run did not reach, or whose call failed, stays with its first date."""
    asked_for = {p["symbol"] for p in todo}
    standing = {s: v for s, v in earlier.items() if s in asked_for and s not in passed}
    for symbol, why in refused.items():
        standing[symbol] = {"why": why, "since": (earlier.get(symbol) or {}).get("since") or day}
    return standing


def run(getter=None, today=None, max_seconds=None, dry_run=False, clock=None):
    """One pass over the live names. Returns the run's summary (see summary_line for the fields)."""
    getter = getter or (lambda url, timeout=30: rate_budget.get(url, timeout=timeout))
    clock = clock or time.monotonic
    today = today or datetime.now(timezone.utc).date()
    yesterday = (today - timedelta(days=1)).isoformat()
    names = ap.live_names()
    plans, current, unreadable = [], 0, {}
    for symbol in names:
        try:
            p = plan(symbol, yesterday)
        except (ValueError, OSError) as exc:  # a file pandas cannot parse is left as it is, and named
            unreadable[symbol] = f"{type(exc).__name__}: {exc}"[:100]
            continue
        if p is None:
            current += 1
        else:
            plans.append(p)
    no_file = [p["symbol"] for p in plans if p.get("skip") == "no file"]
    no_base = {p["symbol"]: p["detail"] for p in plans if p.get("skip") == "no_base"}
    fails_before = load_state(FAILING_STATE, int)
    # names whose call keeps failing go last: in volume order alone, three of them ended every run before the rest
    todo = sorted((p for p in plans if not p.get("skip")),
                  key=lambda p: (fails_before.get(p["symbol"], 0), -p["vol30"]))
    out = {"date": today.isoformat(), "yesterday": yesterday, "live_names": len(names), "current": current,
           "to_ask": len(todo), "no_file": len(no_file), "no_base": no_base, "unreadable": unreadable,
           "written": {}, "refused": {}, "failed": {}, "kept": {}, "no_settlement": {}, "asked": 0, "stopped": None,
           "declare_error": None}
    if dry_run:
        out["would_ask"] = [f"{p['symbol']} {p['start']}..{p['end']} ({len(p['need'])} rows)" for p in todo[:40]]
        out["left"] = len(todo)
        return out
    earlier, passed, filled = load_refused(), set(), load_filled()
    fails = {p["symbol"]: fails_before[p["symbol"]] for p in todo if p["symbol"] in fails_before}
    pending, in_row, started, done = [], 0, clock(), 0
    try:
        for p in todo:
            if max_seconds is not None and clock() - started >= max_seconds:
                out["stopped"] = f"time budget {max_seconds:g}s reached"
                break
            symbol = p["symbol"]
            out["asked"] += 1  # names asked; a name far behind on hourly settlements may take a second page
            try:
                prints, newest, blank = fetch_prints(symbol, p["start"], p["end"], getter)
                through = whole_through(newest)  # a day after it may be a part day: it is never summed
                sums = {d: v for d, v in day_sums(prints, blank).items()
                        if through and p["start"] <= d <= min(p["end"], through)}
                _both, differ = check_page(sums, p["saved"], p["start"], p["end"])
            except BudgetStop as exc:
                out["stopped"] = str(exc)[:120]  # the budget or the vendor said stop; the next run asks for the rest
                break
            except Refused as exc:
                out["refused"][symbol] = str(exc)[:200]
                in_row, done = 0, done + 1
                fails.pop(symbol, None)
                continue
            except Exception as exc:  # noqa: BLE001 - one failed call is that name's, until BREAK_AFTER in a row
                fails[symbol] = fails.get(symbol, 0) + 1
                if fails[symbol] >= STUCK_AFTER:  # one name's fault, not an outage: those spread over the names
                    out["refused"][symbol] = (f"the call failed on {fails[symbol]} runs in a row, last "
                                              f"{type(exc).__name__}: {exc}")[:200]
                else:
                    out["failed"][symbol] = f"{type(exc).__name__}: {exc}"[:160]
                in_row, done = in_row + 1, done + 1
                if in_row >= BREAK_AFTER:
                    # a timeout, a 5xx or an IP ban fails every name alike; asking the rest would extend a ban
                    out["stopped"] = f"{in_row} fetch errors in a row, last: {exc}"[:120]
                    break
                continue
            in_row, done = 0, done + 1
            fails.pop(symbol, None)
            passed.add(symbol)  # the page passed the guard: a refusal of this name from an earlier run is over
            if differ:  # inside the share the guard allows: the saved value stays, and the day is named
                out["kept"][symbol] = differ[:5]
            try:
                wrote = write_funding(p["path"], sums, yesterday, filled)
            except (ValueError, OSError) as exc:
                out["failed"][symbol] = f"not written: {type(exc).__name__}: {exc}"[:160]
                continue
            if not wrote:
                # the vendor has no whole day for the empty rows (a contract halted or settling elsewhere, or the
                # day after not settled yet): nothing is filled in, and the rows are asked for again next run
                out["no_settlement"][symbol] = f"{p['need'][0]}..{p['need'][-1]}, whole days through {through}"
                continue
            new = [d for d in wrote if d > p["last"]]
            out["written"][symbol] = {"days": len(wrote), "first": wrote[0], "last": wrote[-1],
                                      "filled_before_last": len(wrote) - len(new)}
            pending.append(symbol)
            if len(pending) >= ap.DECLARE_EVERY:
                batch, pending = pending, []  # a refused batch is not declared a second time below
                declare(batch)
    except RuntimeError as exc:  # data_guard refused a batch: stop writing, the files written so far stay
        out["declare_error"] = str(exc)[:200]
    finally:
        out["left"] = len(todo) - done
        try:
            declare(pending)
        except RuntimeError as exc:  # the files are written; only their manifest entries are missing
            out["declare_error"] = out["declare_error"] or str(exc)[:200]
        out["standing"] = still_refused(earlier, todo, passed, out["refused"], out["date"])
        for path, was, now in ((REFUSED_STATE, earlier, out["standing"]), (FAILING_STATE, fails_before, fails)):
            if now == was:
                continue
            try:
                save_state(path, now)
            except OSError as exc:  # this run's exit still says what stands; the next run reads the old file
                out["state_error"] = f"{type(exc).__name__}: {exc}"[:160]
    return out


def declare(symbols):
    """data_guard.declare for the files written, by name; a refusal comes back as RuntimeError."""
    if not symbols:
        return None
    return data_guard.declare("data/panel_xs", [os.path.basename(ap.path_for(s)) for s in symbols], REASON)


def exit_code(out):
    """1 when data_guard refused the declaration; else 3 when a refusal stands (this run's or an earlier one the run
    did not pass); else 75 when the run stopped early or a call failed; else 0."""
    if out.get("declare_error"):
        return 1
    if out["refused"] or out.get("standing"):
        return GUARD_EXIT
    if out["stopped"] or out["failed"]:
        return 75
    return 0


def did_something(out):
    """Whether the run asked the vendor for anything or was stopped: a run that found every name current did not."""
    return bool(out["asked"] or out["stopped"] or out.get("declare_error"))


def summary_line(out):
    written = out["written"]
    newest = max((w["last"] for w in written.values()), default=None)
    days = sum(w["days"] for w in written.values())
    refused = out.get("standing", out["refused"])  # this run's refusals and the earlier ones that still stand
    return (f"SUMMARY panel_xs_funding {out['yesterday']}: {out['live_names']} live names, {len(written)} written "
            f"({days} days{', newest ' + newest if newest else ''}), {out['current']} current, "
            f"{len(refused)} refused, {len(out['failed'])} failed, {len(out['no_settlement'])} no settlement, "
            f"{len(out['no_base'])} without saved funding, "
            f"{out.get('left', 0)} left for the next run"
            + (f"; stopped: {out['stopped'][:80]}" if out["stopped"] else "")
            + (f"; DECLARE-REFUSED {out['declare_error'][:80]}" if out.get("declare_error") else ""))


def standing_line(standing, how):
    """One line for refusals from earlier runs that this run did not ask about again."""
    names = sorted(standing)
    shown = " ".join(names[:SHOW]) + (f" and {len(names) - SHOW} more" if len(names) > SHOW else "")
    since = min(str((v or {}).get("since") or "?") for v in standing.values())
    return (f"REFUSED panel_xs_funding: {len(names)} name(s) still refused since {since}, {how}, nothing written: "
            f"{shown} (ops/panel_xs_funding_refused.json)")


def lines(out):
    """The REFUSED and failed names, one a line (at most SHOW each), the refusals that stand from earlier runs, then
    the SUMMARY line."""
    text = []
    for key, label in (("refused", "REFUSED"), ("failed", "FAILED")):
        items = list(out[key].items())
        text += [f"{label} panel_xs_funding {symbol}: {why}, nothing written" for symbol, why in items[:SHOW]]
        if len(items) > SHOW:
            text.append(f"{label} panel_xs_funding: and {len(items) - SHOW} more (results/{out['date']}_xs_funding.json)")
    carried = {s: v for s, v in (out.get("standing") or {}).items() if s not in out["refused"]}
    if carried:
        text.append(standing_line(carried, "not passed this run"))
    return text + [summary_line(out)]


def earlier_record(day, root=ROOT):
    """The payload of today's results/<date>_xs_funding.json, or None when there is none or it cannot be read."""
    try:
        with open(os.path.join(root, "results", f"{day}_xs_funding.json")) as fh:
            payload = json.load(fh)
    except (OSError, ValueError):
        return None
    return {k: v for k, v in payload.items() if k != "provenance"} if isinstance(payload, dict) else None


def record(out, code, writer=None, earlier=None):
    """Write the day's record: the earlier runs of the day kept, this run added. Returns the path."""
    if writer is None:
        from regime_tester.results_io import write_result as writer
    run_entry = {"at": datetime.now(timezone.utc).strftime("%H:%M:%SZ"), "exit": code,
                 **{k: out[k] for k in ("asked", "written", "refused", "failed", "kept", "no_settlement", "stopped",
                                        "declare_error")},
                 "current": out["current"], "left": out.get("left", 0)}
    earlier = earlier or {}
    written = dict(earlier.get("written") or {})
    for symbol, got in out["written"].items():
        before = written.get(symbol)
        written[symbol] = got if before is None else {
            "days": before["days"] + got["days"], "first": min(before["first"], got["first"]),
            "last": max(before["last"], got["last"]),
            "filled_before_last": before.get("filled_before_last", 0) + got["filled_before_last"]}
    payload = {"date": out["date"], "yesterday": out["yesterday"], "written": written,
               "refused": out["refused"], "standing_refused": out.get("standing", {}), "no_base": out["no_base"],
               "unreadable": out["unreadable"],
               "runs": list(earlier.get("runs") or []) + [run_entry]}
    return writer("xs_funding", payload, inputs=["data/panel_xs", "data/universe.csv"])


def main(argv=None, getter=None, today=None, writer=None, reader=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--max-seconds", type=float, help="start no new name after this many seconds")
    parser.add_argument("--dry-run", action="store_true", help="say what would be asked; no call, no write")
    args = parser.parse_args(argv)
    if not args.dry_run:
        ready, why = append_done(today)
        if not ready:  # nothing read, asked or recorded: the next scheduled run asks again
            print(f"WAITING panel_xs_funding: {why}; run it again once that day is done")
            standing = load_refused()
            if standing:
                # exit 3, not 75, while a refusal stands: the health check reads the previous hour's record, so a
                # clean 00:35 wait would post the refusal as cleared at 01:05 and as new again at 02:05
                print(standing_line(standing, "not asked while waiting"))
                return GUARD_EXIT
            return 75
    out = run(getter=getter, today=today, max_seconds=args.max_seconds, dry_run=args.dry_run)
    if args.dry_run:
        print(json.dumps({k: out[k] for k in ("live_names", "current", "to_ask", "no_file", "would_ask")}))
        print(f"SUMMARY panel_xs_funding dry run {out['yesterday']}: {out['to_ask']} names to ask, {out['current']} "
              f"current, {len(out['no_base'])} without saved funding, {len(out['unreadable'])} unreadable")
        return 0
    code = exit_code(out)
    if did_something(out):
        try:
            path = record(out, code, writer=writer, earlier=(reader or earlier_record)(out["date"]))
            out["result"] = os.path.relpath(path, ROOT)
        except Exception as exc:  # noqa: BLE001 - the files are written and declared; only the record is missing
            print(f"UNSTAMPED panel_xs_funding: {type(exc).__name__}: {exc}"[:200])
            code = 1 if code == 0 else code
    for text in lines(out):
        print(text)
    return code


if __name__ == "__main__":
    sys.exit(main())
