"""Run the paper desk once: book what is closed, check the brake and the live record, freeze this week's targets, write.

A paper book. No order, no exchange key, no vendor call and no model: every input is a file already in the repository, and
the rules are research/outside/LS2_PREREG.md, as regime_tester/desk.py and regime_tester/ls_core.py state them.

Each run, in this order
  0  the renames of a run that was cut off in the middle of them (step 4)
  1  the rule to hold, from the newest verified results/*_ls2_score.json, else first_rule in ops/desk.json
  2  every closed day not booked yet: the open book's marks, then the entry or exit at that close, the brake, the looks
  3  on a Tuesday (UTC) without targets for yesterday's Monday: read the list, making it first if it is not there, and
     freeze results/desk_targets/<week>.json. Never written twice, and never from the entry close on. It waits for
     Monday's bars and for days the panel lacks, as desk.list_waits_for says. Frozen all the same from 16:00 UTC on, it
     names the coins that missing bars kept out: in the file, in the FROZEN line and on the page
  4  the files below, all or none: ops/locks/desk_commit.json lists them between the last write and the last rename

"enabled": false in ops/desk.json acts from the next list on. A list that is frozen by then is entered and held to its exit,
because §16 has no other way out than the exit by time and the brake.

Reads   ops/desk.json, research/outside/ls2_classes.json, data/panel_xs/binance_*USDT.csv, data/binance_listings.csv,
        results/ls_ledger.csv or results/ls2_ledger.csv, dashboard/keys/ls_board.json (the history test shown),
        ops/panel_append_state.json (which day's bars are all in), ops/results_ledger.jsonl (whether a score record is lost)
Writes  results/desk_targets/<week>.json   the frozen week, stamped by write_result
        results/desk_trades.csv            a row per fill
        results/desk_positions.csv         a row per position and day, the BTC hedge included
        results/desk_nav.csv               a row per day: the index, its parts, the drawdown, and any stop
        dashboard/keys/desk.json           the page's key
        ops/desk_refused.json              what an exit 2 or 3 is about, {name: {"why", "since"}}, until a run without it:
                                           the health check posts each name once (scripts/scheduler.py, standing)
A list that is missing is made by its own script (alt_ls_board.py --mode xs, or ls2_run.py --stage week), which writes its
own ledger. This script never writes one, nor signals/book.csv.

Exit 0   done, nothing left to do now
     75  something is not on file yet, and the next hourly run tries again: a WAIT line says what
     2   no new targets can be taken: ops/desk.json, the score record or the freeze itself is at fault, and a DESK-CONFIG
         or DESK-FREEZE line says why; or it is past 17:00 UTC on the Tuesday and the list still waits (DESK-LATE). The
         open book is still marked, under its own frozen config
     3   DESK-REFUSED: the parts, positions and index do not add up, or an input cannot be read. No file of the book or the
         page was written

Usage: sh scripts/py scripts/desk_run.py [--check]
  --check  look only, for the day before a list: the config, the rule, the panel's last full day, who is tradeable on it,
           what missing bars and missing funding cost, whether a list would have to wait, and the last list sized on trial.
           Writes nothing, takes no lock, starts no other script and asks no vendor, so it can run beside the scheduler at
           any hour. Exit 0: a list of that day could be frozen. 75: it would have to wait. 2 and 3 as above
"""

from __future__ import annotations

import argparse
import contextlib
import csv
import fcntl
import glob
import hashlib
import io
import json
import os
import resource
import subprocess
import sys
import time
from datetime import datetime, timedelta, timezone

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "scripts"))

from alt_ls_board import LATE  # noqa: E402
from dashboard_io import clean  # noqa: E402
from regime_tester import desk as dk  # noqa: E402
from regime_tester import ls_core as ls  # noqa: E402
from regime_tester.panel_long import shift  # noqa: E402
from regime_tester.results_io import payload_sha256, verify_result, write_result  # noqa: E402

DONE, WAIT, FAULT, REFUSED = 0, 75, 2, 3
FILES = {"trades": dk.TRADE_FIELDS, "positions": dk.POSITION_FIELDS, "nav": dk.NAV_FIELDS}  # results/desk_<name>.csv
MAKERS = {dk.ALT_LS: ("alt_ls_board.py", "--mode", "xs"), dk.THREE: ("ls2_run.py", "--stage", "week"),
          dk.FUNDING: ("ls2_run.py", "--stage", "week")}
MAKER_SECONDS = 600  # the scheduler gives the whole job 900
WRITES = (*(f"results/desk_{name}.csv" for name in FILES), "dashboard/keys/desk.json")
COMMIT, NEXT = "ops/locks/desk_commit.json", ".next"
STANDING = "ops/desk_refused.json"
LATE_HOUR = 17  # UTC on the Tuesday: from then on a list that still waits is a fault, with seven hours left to look


class Refused(Exception):
    """The run stops and writes nothing of the book or the page."""


# ---------------------------------------------------------------- files in
def read_json(path, default=None):
    try:
        with open(path, encoding="utf-8") as handle:
            return json.load(handle)
    except FileNotFoundError:
        return default


def read_rows(path, fields):
    """One of the desk's CSV files as typed rows; no file is no rows. Other columns than fields are refused."""
    if not os.path.exists(path):
        return []
    with open(path, newline="", encoding="utf-8") as handle:
        got = csv.DictReader(handle)
        if tuple(got.fieldnames or ()) != fields:
            raise Refused(f"{os.path.basename(path)} has other columns than this script writes")
        return [{k: v if k in dk.TEXT else int(v) if k in dk.WHOLE else float(v) if v else None for k, v in row.items()}
                for row in got]


def read_targets(root):
    """({Monday: Targets}, notes) from results/desk_targets. A file edited since it was written is refused. One written from
    its entry close on is no target: that week was missed, and nothing is filled in afterwards (§16)."""
    out, notes = {}, []
    for path in sorted(glob.glob(os.path.join(root, "results", "desk_targets", "*.json"))):
        name, got = os.path.basename(path)[:-len(".json")], read_json(path)
        stamp = got.pop("provenance", None) or {}
        if got.get("week") != name or dk.weekday(name) != 0 or stamp.get("payload_sha256") != payload_sha256(got):
            raise Refused(f"results/desk_targets/{name}.json was changed after it was frozen")
        if got["frozen_at"] >= f"{dk.deadline(name):%Y-%m-%dT%H:%M:%SZ}":
            notes.append(f"The targets of {name} were written after their entry close and are not used.")
            continue
        out[name] = dk.Targets(got)
    return out, notes


def read_score(root, weeks):
    """(record, its day, notes) of the newest results/*_ls2_score.json that verifies, or (None, "", notes) before LS2 is scored.

    dk.BadConfig when there was a score and none can be used. Reading that as "not scored yet" would put first_rule, which a
    verdict has retired, back on the desk. Signs of a score: a file, a line of one in ops/results_ledger.jsonl, or a frozen
    week that holds an LS2 rule."""
    notes = []
    for path in sorted(glob.glob(os.path.join(root, "results", "*_ls2_score.json")), reverse=True):
        bad = verify_result(path, root=root)
        if not bad:
            return read_json(path), os.path.basename(path)[:10], notes
        notes.append(f"{os.path.basename(path)} does not verify and is not used: {bad[0]}.")
    lost = ls.lost_scores(root)
    if notes or lost or any(targets.rule in dk.BOOKS for targets in weeks.values()):
        raise dk.BadConfig(" ".join([*notes, *(f"{path} was written and is gone." for path in lost)])
                           or "a frozen week holds an LS2 rule, and results has no score record.")
    return None, "", notes


def read_list(root, rule, week):
    """The rows a rule's ledger has for one Monday."""
    path = os.path.join(root, "results", "ls_ledger.csv" if rule == dk.ALT_LS else "ls2_ledger.csv")
    if not os.path.exists(path):
        return []
    with open(path, newline="", encoding="utf-8") as handle:
        return [row for row in csv.DictReader(handle) if row["week"] == week
                and (rule == dk.ALT_LS or row["book"] in (dk.BOOKS[rule], rule))]


def make_list(root, rule):
    """Run the rule's own maker. Returns the last line it printed, for the case that the list is still missing."""
    script, *args = MAKERS[rule]
    try:
        got = subprocess.run([sys.executable, os.path.join(root, "scripts", script), *args], cwd=root, text=True,
                             stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=MAKER_SECONDS)
    except subprocess.TimeoutExpired:
        return f"{script} did not finish in {MAKER_SECONDS} s"
    return f"{script} exit {got.returncode}: {(got.stdout.strip().splitlines() or ['no output'])[-1][:200]}"


# ---------------------------------------------------------------- files out
def as_csv(rows, fields):
    out = io.StringIO()
    writer = csv.writer(out, lineterminator="\n")
    writer.writerow(fields)
    writer.writerows([["" if row[k] is None else repr(row[k]) if isinstance(row[k], float) else row[k] for k in fields]
                      for row in rows])
    return out.getvalue()


def replace_all(root, files):
    """Write {path under root: text}, all or none, also when the process is killed or the box stops on the way.

    Every changed file is first written whole and synced beside its place, as <path>.next. Then COMMIT is written, with the
    sum of each, and from there on the new files count: they are renamed into place, and finish() does the renames a run did
    not get to. Until COMMIT is there the old files count, so a full disk changes nothing.
    """
    plan = {}
    try:
        for path, text in files.items():
            data, place = text.encode("utf-8"), os.path.join(root, path)
            if _sum(place) == hashlib.sha256(data).hexdigest():
                continue
            os.makedirs(os.path.dirname(place), exist_ok=True)
            plan[path] = hashlib.sha256(data).hexdigest()
            _write(place + NEXT, data)
        if not plan:
            return
        _write(os.path.join(root, COMMIT + NEXT), json.dumps(plan).encode("utf-8"))
    except BaseException:
        for path in (*plan, COMMIT):
            with contextlib.suppress(FileNotFoundError):
                os.remove(os.path.join(root, path + NEXT))
        raise
    os.replace(os.path.join(root, COMMIT + NEXT), os.path.join(root, COMMIT))
    finish(root)


def finish(root):
    """Do the renames that COMMIT lists, if it is there, and clear away what else a run that was cut off left.

    A file that is neither in place nor beside it was changed by someone since: then nothing is renamed, and the sums of the
    files as they are decide whether the desk goes on."""
    commit = os.path.join(root, COMMIT)
    try:
        plan = read_json(commit, {})
    except ValueError:
        plan = {}
    plan = {path: want for path, want in plan.items() if path in WRITES} if isinstance(plan, dict) else {}
    to_do = [path for path, want in plan.items() if _sum(os.path.join(root, path) + NEXT) == want]
    if all(path in to_do or _sum(os.path.join(root, path)) == want for path, want in plan.items()):
        for path in to_do:
            os.replace(os.path.join(root, path) + NEXT, os.path.join(root, path))
        for folder in {os.path.dirname(path) for path in to_do}:
            _sync_folder(os.path.join(root, folder))
    for path in (commit, *(os.path.join(root, path) + NEXT for path in (*WRITES, COMMIT)),
                 *glob.glob(os.path.join(root, "results", "desk_targets", "*.tmp"))):  # write_result's
        with contextlib.suppress(FileNotFoundError):
            os.remove(path)


def _write(path, data):
    with open(path, "wb") as handle:
        handle.write(data)
        handle.flush()
        os.fsync(handle.fileno())
    _sync_folder(os.path.dirname(path))


def _sync_folder(path):
    """So that the names in it outlast a power cut as well as the files do, where the file system can do that."""
    with contextlib.suppress(OSError):
        at = os.open(path, os.O_RDONLY)
        try:
            os.fsync(at)
        finally:
            os.close(at)


def _sum(path):
    try:
        with open(path, "rb") as handle:
            return hashlib.sha256(handle.read()).hexdigest()
    except FileNotFoundError:
        return None


def standing(root):
    """What STANDING holds; {} without one, or with one that cannot be read."""
    got = {}
    with contextlib.suppress(OSError, ValueError):
        got = read_json(os.path.join(root, STANDING), {})
    return {name: row for name, row in got.items() if isinstance(row, dict)} if isinstance(got, dict) else {}


def stand(root, faults, day, over=True):
    """Keep STANDING at {name: {"why", "since"}} of faults, each with the day it was first seen. over: the run looked at
    everything, so a name that is not in faults is settled; a refused run did not get that far and leaves the others. The
    scheduler reads the file only after an exit 2 or 3, and an unwritable one leaves it the exit code and the line printed."""
    path, before = os.path.join(root, STANDING), standing(root)
    now = {name: {"why": why, "since": before.get(name, {}).get("since") or day} for name, why in faults.items()}
    now = now if over else {**before, **now}
    try:
        if now and now != before:
            _write(path + NEXT, json.dumps(now, indent=1).encode("utf-8"))
            os.replace(path + NEXT, path)
        elif not now and os.path.exists(path):
            os.remove(path)
    except OSError:
        with contextlib.suppress(OSError):
            os.remove(path + NEXT)


# ---------------------------------------------------------------- the run
def open_book(root):
    """(the desk as booked, notes), or Refused when its files do not add up."""
    weeks, notes = read_targets(root)
    desk = dk.Desk(weeks, **{name: read_rows(os.path.join(root, "results", f"desk_{name}.csv"), fields)
                             for name, fields in FILES.items()})
    if any(row["week"] and row["week"] not in weeks for row in desk.nav):
        raise Refused("the index has a week whose targets file is gone")
    if desk.problems():
        raise Refused("the files on disk do not add up: " + "; ".join(desk.problems()[:3]))
    return desk, notes


def settings(root, weeks, notes):
    """(config or None, its epoch, the score record, its day, the verdicts, faults). What is wrong goes on notes in words for
    the page, on a DESK-CONFIG line, and in faults under the name it stands by."""
    config, epoch, faults = None, None, {}
    try:
        with open(os.path.join(root, "ops", "desk.json"), encoding="utf-8") as handle:
            config = dk.read_config(handle.read())
        if weeks and config["epoch"] < max(t.config["epoch"] for t in weeks.values()):
            config = None
            raise dk.BadConfig("the epoch is lower than one already used")
        epoch = config["epoch"]
    except (OSError, dk.BadConfig) as exc:
        faults["config"] = f"ops/desk.json cannot be used: {exc}"
        notes.append(f"ops/desk.json cannot be used ({exc}): no new list is taken until it is fixed.")
        print(f"DESK-CONFIG {exc}")
    record, scored, verdict = None, "", None
    try:
        record, scored, skipped = read_score(root, weeks)
        notes += skipped
        verdict = dk.verdicts(record) if record else None
    except ValueError as exc:  # a BadConfig too
        config = None
        faults["score_record"] = str(exc)
        notes.append(f"The LS2 score record cannot be used ({exc}): no new list is taken until it is back as it was written.")
        print(f"DESK-CONFIG the LS2 score record cannot be used: {exc}")
    return config, epoch, record, scored, verdict, faults


def read_bars(root, now, keep):
    """(the bars through yesterday, the last day the append is done with)."""
    classes = read_json(os.path.join(root, "research", "outside", "ls2_classes.json"))
    if classes is None:
        raise Refused("research/outside/ls2_classes.json is not there, so the coins cannot be told from the rest")
    done = ls.appended(root)
    return ls.load(root, classes, history=False, today=f"{now:%Y-%m-%d}", keep=keep), done


def freeze(root, desk, bars, done, clock, config, rule, verdict):
    """Step 3. Returns what it waits for, or None: done, not the day for it, or nothing to hold."""
    now = clock()
    week = shift(f"{now:%Y-%m-%d}", -1)
    path = f"results/desk_targets/{week}.json"
    if dk.weekday(week) != 0 or os.path.exists(os.path.join(root, path)):
        return None
    if not config["enabled"] or rule is None or desk.held_back(config["epoch"]):
        return None
    if desk.nav and desk.last["date"] < week:
        return "the book is not marked through Monday yet, so this week's list is not taken yet"
    bars = ls.new_list_bars(bars)
    short = dk.list_waits_for(bars, week, now, done)
    if short:
        return short
    if not ls.tradeable(bars, week):
        return f"no contract on file is tradeable on {week}"
    rows = read_list(root, rule, week)
    if not rows:
        said = make_list(root, rule)
        rows = read_list(root, rule, week)
        if not rows:
            return f"there is no list for {week}; {said}"
    now = clock()  # making the list can take minutes
    if now >= dk.deadline(week):
        return None
    last = desk.weeks[max(desk.weeks)] if desk.weeks else None
    payload = dk.freeze(bars, week, rule, rows, config, dk.next_epoch(last, config, rule), now,
                        (verdict or {}).get(dk.BOOKS.get(rule)), LATE)
    write_result("desk_targets", payload, path=path, root=root,
                 inputs=["data/panel_xs", "results/ls_ledger.csv" if rule == dk.ALT_LS else "results/ls2_ledger.csv"])
    desk.weeks[week] = dk.Targets(payload)
    sides, lost = [p["side"] for p in payload["positions"]], payload["lost"]
    print(f"FROZEN {path}: {rule}, {sides.count('long')} long, {sides.count('short')} short, {len(payload['dropped'])} left out"
          + (f"; missing daily bars alone kept {len(lost)} coins off the list: {dk.some(lost)}" if lost else ""))
    return None


def run(root, clock):
    """One run under the lock. Returns the exit code."""
    now = clock()
    finish(root)
    desk, notes = open_book(root)
    config, epoch, record, scored, verdict, faults = settings(root, desk.weeks, notes)
    rule = dk.choose_rule(verdict, config["first_rule"]) if config else None

    def idle(day):
        if config is None:
            return "missed"
        if not config["enabled"]:
            return "off"
        return "missed" if dk.choose_rule(verdict if scored <= day else None, config["first_rule"]) else "flat"

    bars, done = read_bars(root, now, desk.needs())
    replaced = desk.refund(bars, now)
    waits = [desk.advance(bars, now, idle, done, epoch)]
    if desk.problems():
        raise Refused("; ".join(desk.problems()[:3]))
    if config:
        try:
            waits.append(freeze(root, desk, bars, done, clock, config, rule, verdict))
            if waits[-1] and now.hour >= LATE_HOUR:  # freeze() waits on a Tuesday only
                faults["list"] = f"none yet for {shift(f'{now:%Y-%m-%d}', -1)}, to be entered at 24:00 UTC: {waits[-1]}"
                print(f"DESK-LATE {faults['list']}")
        except Exception as exc:  # noqa: BLE001 - the open book's marks are still written, and the exit code says so
            faults["list"] = f"it could not be sized: {type(exc).__name__}: {str(exc)[:200]}"
            notes.append(f"This week's list could not be sized ({type(exc).__name__}): tried again every hour until its close.")
            print(f"DESK-FREEZE {type(exc).__name__}: {str(exc)[:300]}")
    waits = [w for w in waits if w]
    board = read_json(os.path.join(root, "dashboard", "keys", "ls_board.json"))
    key = dk.page(desk, bars, now, rule, verdict, config, lambda shown: dk.history(shown, board, record),
                  [*notes, *(f"{w[0].upper()}{w[1:]}." for w in waits)])
    files = {f"results/desk_{name}.csv": as_csv(getattr(desk, name), fields) for name, fields in FILES.items() if desk.nav}
    replace_all(root, {**files, "dashboard/keys/desk.json": json.dumps(clean(key), separators=(",", ":"), allow_nan=False)})
    for line in replaced:
        print(f"FUNDED {line}: the real funding replaced the charge")
    for line in waits:
        print(f"WAIT {line}")
    said = f"DESK {key['as_of'] or 'not started'}: {key['status']}, rule {key['rule']}"
    if desk.nav:
        said += (f", index {desk.last['index']:.2f}, {desk.last['drawdown_pct']:.2f}% below its peak, {len(key['positions'])} "
                 f"positions, {key['live']['weeks']} weeks counted, {key['live']['missed']} missed")
    print(said)
    stand(root, faults, f"{now:%Y-%m-%d}")
    return FAULT if faults else WAIT if waits else DONE


# ---------------------------------------------------------------- the look before a list
def check(root, now):
    """--check: what the next list would find, as lines. Reads what run() reads and writes nothing, not even a lock file.

    The day looked at is the last one that is whole on file, which on a Tuesday is Monday itself. The newest list there is of
    the rule is sized on it as freeze() would do it, and thrown away."""
    began, today, yesterday = time.monotonic(), f"{now:%Y-%m-%d}", shift(f"{now:%Y-%m-%d}", -1)
    print(f"CHECK    {now:%Y-%m-%dT%H:%MZ}, only looking: nothing is written")
    for tries in (2, 1, 0):  # a run beside this one may be renaming its files this very second
        try:
            desk, notes = open_book(root)
            break
        except Refused:
            if not tries:
                raise
            time.sleep(1)
    config, _, _, _, verdict, faults = settings(root, desk.weeks, notes)
    rule = dk.choose_rule(verdict, config["first_rule"]) if config else None
    judged, stopped = (verdict or {}).get(dk.BOOKS.get(rule)), bool(config) and desk.held_back(config["epoch"])
    if config:
        print(f"config   {'switched on' if config['enabled'] else 'SWITCHED OFF'}, epoch {config['epoch']}, "
              f"{config['side_pct']:g}% of the book a side, brake at {config['brake_pct']:g}%")
    print("rule     " + (f"{rule}, label {dk.label(rule, judged)}" if rule else "none") + "; "
          + ("LS2: " + ", ".join(f"{book} {said}" for book, said in verdict.items()) if verdict else "LS2 is not scored yet"))
    print("book     " + (f"booked through {desk.last['date']}, {desk.last['status']}" if desk.nav else "not started")
          + ("; STOPPED, and no list is taken under this epoch" if stopped else ""))

    bars, done = read_bars(root, now, desk.needs())
    bars = ls.new_list_bars(bars)
    day = next((d for d in (shift(today, -n) for n in range(1, ls.USUAL_DAYS + 1)) if ls.day_on_file(bars, d, now, done)), None)
    if day is None:
        raise Refused(f"no day of the last {ls.USUAL_DAYS} is whole in data/panel_xs")
    week = bars.close.loc[shift(day, -ls.WEEK):day].notna()
    quiet = [{"symbol": dk.plain(c)} for c in week.columns[week.any() & ~week.iloc[-1]]]
    print(f"panel    last whole day {day}{'' if day == yesterday else f', which is not yesterday ({yesterday})'}: "
          f"{int(week.iloc[-1].sum())} contracts have its bar; {_count(quiet, 'with one in the week before lack it')}; the append is "
          f"done through {done or 'no day it names'}")
    can, paid, (lost, of) = ls.tradeable(bars, day), ls.eligible(bars, day), dk.lost_to_holes(bars, day)
    unpaid = [{"symbol": dk.plain(c)} for c in can if c not in paid]
    print(f"coins    {len(can)} tradeable on it, {len(paid)} of them eligible (funding too); "
          f"{_count(unpaid, 'lack funding')}")
    print(f"holes    {_count(lost, f'of {of} are lost to missing daily bars alone')}")

    why = None if config else "ops/desk.json or the score record cannot be used"
    why = why or (None if config["enabled"] else "the desk is switched off") or ("the desk is stopped" if stopped else None) or (
        None if rule else "there is no rule to hold")
    clock = now if day == yesterday else dk.midnight(shift(day, 1)) + timedelta(hours=ls.GRACE_HOURS)
    short = dk.list_waits_for(bars, day, clock, done) or (None if can else "no contract on file is tradeable") or (
        f"an LS2 list needs {ls.MIN_NAMES} eligible coins" if rule in dk.BOOKS and len(paid) < ls.MIN_NAMES else None)
    print("list     " + (f"none will be taken: {why}" if why else f"one of {day} would have to wait: {short}" if short else
                         f"one of {day} could be frozen") + f"; {_next_list(root, now, rule)}")
    if rule and can and not why:
        faults.update(_trial(root, bars, day, rule, config, desk, now, judged))
    peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss * (1 if sys.platform == "darwin" else 1024)  # bytes, or KB
    print(f"run      {time.monotonic() - began:.1f} s, {peak / 2 ** 20:.0f} MB at the peak")
    return FAULT if faults else WAIT if short or why else DONE


def _count(rows, what):
    return f"{len(rows) or 'none'} {what}" + (f" ({dk.some(rows)})" if rows else "")


def _next_list(root, now, rule):
    """Which Monday's list comes next, and what there is of it."""
    today = f"{now:%Y-%m-%d}"
    week = shift(today, -1 if dk.weekday(today) == 1 else -dk.weekday(today) % 7)
    said = f"the next is of Monday {week}, frozen on Tuesday {shift(week, 1)}, entered at its close"
    if os.path.exists(os.path.join(root, "results", "desk_targets", f"{week}.json")):
        return f"{said}, and it is frozen"
    return f"{said}, and its rows are on file" if rule and read_list(root, rule, week) else said


def _trial(root, bars, day, rule, config, desk, now, verdict):
    """Size the newest list of that rule as if it were that day's, and print what it would trade. Returns faults."""
    path, rows = os.path.join(root, "results", "ls_ledger.csv" if rule == dk.ALT_LS else "ls2_ledger.csv"), []
    if os.path.exists(path):
        with open(path, newline="", encoding="utf-8") as handle:
            week = max((row["week"] for row in csv.DictReader(handle)), default="")
        rows = [{**row, "week": day, "listed_at": ""} for row in read_list(root, rule, week)
                if (week, row["side"], row["symbol"]) not in LATE]
    if not rows:
        print(f"trial    no earlier list of {rule} to size")
        return {}
    last = desk.weeks[max(desk.weeks)] if desk.weeks else None
    try:
        got = dk.freeze(bars, day, rule, rows, config, dk.next_epoch(last, config, rule), now, verdict)
    except Exception as exc:  # noqa: BLE001 - what it is for: the same would stop Tuesday's freeze
        print(f"trial    DESK-FREEZE {type(exc).__name__}: {str(exc)[:300]}")
        return {"list": str(exc)}
    sides, out = [p["side"] for p in got["positions"]], [f"{p['symbol']} ({p['reason']})" for p in got["dropped"]]
    print(f"trial    the list of {week} sized on {day}: {sides.count('long')} long, {sides.count('short')} short, BTC hedge "
          f"{got['hedge_pct']:+.2f}% of the book; {len(out) or 'none'} left out" + (f": {'; '.join(out[:6])}" if out else ""))
    return {}


def main(argv=None, clock=None, root=ROOT):
    parser = argparse.ArgumentParser(prog="desk_run.py", description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--check", action="store_true", help="look only: nothing is written")
    looking, clock = parser.parse_args(argv).check, clock or (lambda: datetime.now(timezone.utc))
    if looking:
        try:
            return check(root, clock())
        except (Refused, ValueError, KeyError, OSError) as exc:
            print(f"DESK-REFUSED {exc if isinstance(exc, Refused) else f'{type(exc).__name__}: {exc}'}")
            return REFUSED
    os.makedirs(os.path.join(root, "ops", "locks"), exist_ok=True)
    with open(os.path.join(root, "ops", "locks", "desk.lock"), "a", encoding="utf-8") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            still = standing(root)  # a clean exit here would post as cleared what the run at work is about to find again
            print("WAIT another desk_run.py is at work" + (f"; still refused: {', '.join(sorted(still))}" if still else ""))
            return FAULT if still else WAIT
        try:
            return run(root, clock)
        except (Refused, ValueError, KeyError, OSError) as exc:
            why = str(exc) if isinstance(exc, Refused) else f"{type(exc).__name__}: {exc}"
            print(f"DESK-REFUSED {why}. The book was not written")
            stand(root, {"book": why}, f"{clock():%Y-%m-%d}", over=False)
            return REFUSED


if __name__ == "__main__":
    sys.exit(main())
