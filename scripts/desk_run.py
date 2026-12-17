"""Run the paper desk once: book what is closed, check the brake and the live record, freeze this week's targets, write.

A paper book. No order, no exchange key, no vendor call and no model: every input is a file already in the repository, and
the rules are research/outside/LS2_PREREG.md, as regime_tester/desk.py and regime_tester/ls_core.py state them.

Each run, in this order
  1  the rule to hold, from the newest verified results/*_ls2_score.json, else first_rule in ops/desk.json
  2  every closed day not booked yet: the open book's marks, then the entry or exit at that close, the brake, the looks
  3  on a Tuesday (UTC) without targets for yesterday's Monday: read the list, making it first if it is not there, and
     freeze results/desk_targets/<week>.json. Never written twice, and never from the entry close on
  4  the files below, all or none

Reads   ops/desk.json, research/outside/ls2_classes.json, data/panel_xs/binance_*USDT.csv, data/binance_listings.csv,
        results/ls_ledger.csv or results/ls2_ledger.csv, dashboard/keys/ls_board.json (the history test shown)
Writes  results/desk_targets/<week>.json   the frozen week, stamped by write_result
        results/desk_trades.csv            a row per fill
        results/desk_positions.csv         a row per position and day, the BTC hedge included
        results/desk_nav.csv               a row per day: the index, its parts, the drawdown, and any stop
        dashboard/keys/desk.json           the page's key
A list that is missing is made by its own script (alt_ls_board.py --mode xs, or ls2_run.py --stage week), which writes its
own ledger. This script never writes one, nor signals/book.csv.

Exit 0   done, nothing left to do now
     75  something is not on file yet, and the next hourly run tries again: a WAIT line says what
     2   no new targets can be taken: ops/desk.json, the score record or the freeze itself is at fault, and a DESK-CONFIG
         or DESK-FREEZE line says why. The open book is still marked, under its own frozen config
     3   DESK-REFUSED: the parts, positions and index do not add up, or an input cannot be read. Nothing was written

Usage: sh scripts/py scripts/desk_run.py
"""

from __future__ import annotations

import argparse
import contextlib
import csv
import fcntl
import glob
import io
import json
import os
import subprocess
import sys
from datetime import datetime, timezone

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


class Refused(Exception):
    """The run stops and writes nothing."""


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


def read_score(root):
    """(record, its day, notes) of the newest results/*_ls2_score.json that verifies, or (None, "", notes)."""
    notes = []
    for path in sorted(glob.glob(os.path.join(root, "results", "*_ls2_score.json")), reverse=True):
        bad = verify_result(path, root=root)
        if not bad:
            return read_json(path), os.path.basename(path)[:10], notes
        notes.append(f"{os.path.basename(path)} does not verify and is not used: {bad[0]}.")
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


def replace_all(files):
    """Write {path: text}: every new file whole and synced beside its place first, then all of them renamed into it. A full
    disk stops this before the first rename, so the files never tell different stories. Unchanged ones are left."""
    ready = []
    try:
        for path, text in files.items():
            with contextlib.suppress(FileNotFoundError), open(path, newline="", encoding="utf-8") as handle:
                if handle.read() == text:
                    continue
            os.makedirs(os.path.dirname(path), exist_ok=True)
            ready.append((f"{path}.{os.getpid()}.tmp", path))
            with open(ready[-1][0], "w", newline="", encoding="utf-8") as handle:
                handle.write(text)
                handle.flush()
                os.fsync(handle.fileno())
        for tmp, path in ready:
            os.replace(tmp, path)
    finally:
        for tmp, _ in ready:
            with contextlib.suppress(FileNotFoundError):
                os.remove(tmp)


# ---------------------------------------------------------------- the run
def freeze(root, desk, bars, clock, config, rule, verdict):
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
    if not dk.monday_complete(bars, week, now):
        return f"Monday's bar ({week}) is not complete on file"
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
    sides = [p["side"] for p in payload["positions"]]
    print(f"FROZEN {path}: {rule}, {sides.count('long')} long, {sides.count('short')} short, {len(payload['dropped'])} left out")
    return None


def run(root, clock):
    """One run under the lock. Returns the exit code."""
    now = clock()
    weeks, notes = read_targets(root)
    desk = dk.Desk(weeks, **{name: read_rows(os.path.join(root, "results", f"desk_{name}.csv"), fields)
                             for name, fields in FILES.items()})
    if any(row["week"] and row["week"] not in weeks for row in desk.nav):
        raise Refused("the index has a week whose targets file is gone")
    if desk.problems():
        raise Refused("the files on disk do not add up: " + "; ".join(desk.problems()[:3]))
    config, code = None, DONE
    try:
        with open(os.path.join(root, "ops", "desk.json"), encoding="utf-8") as handle:
            config = dk.read_config(handle.read())
        if weeks and config["epoch"] < max(t.config["epoch"] for t in weeks.values()):
            config = None
            raise dk.BadConfig("the epoch is lower than one already used")
    except (OSError, dk.BadConfig) as exc:
        code = FAULT
        notes.append(f"ops/desk.json cannot be used ({exc}): no new list is taken until it is fixed.")
        print(f"DESK-CONFIG {exc}")
    record, scored, skipped = read_score(root)
    notes += skipped
    verdict = None
    try:
        verdict = dk.verdicts(record) if record else None
    except ValueError as exc:
        config, code = None, FAULT
        notes.append(f"The LS2 score record cannot be read ({exc}): no new list is taken.")
        print(f"DESK-CONFIG {exc}")
    rule = dk.choose_rule(verdict, config["first_rule"]) if config else None

    def idle(day):
        if config is None:
            return "missed"
        if not config["enabled"]:
            return "off"
        return "missed" if dk.choose_rule(verdict if scored <= day else None, config["first_rule"]) else "flat"

    classes = read_json(os.path.join(root, "research", "outside", "ls2_classes.json"))
    if classes is None:
        raise Refused("research/outside/ls2_classes.json is not there, so the coins cannot be told from the rest")
    bars = ls.load(root, classes, history=False, today=f"{now:%Y-%m-%d}")
    replaced = desk.refund(bars, now)
    waits = [desk.advance(bars, now, idle)]
    if desk.problems():
        raise Refused("; ".join(desk.problems()[:3]))
    if config:
        try:
            waits.append(freeze(root, desk, bars, clock, config, rule, verdict))
        except Exception as exc:  # noqa: BLE001 - the open book's marks are still written, and the exit code says so
            code = FAULT
            notes.append(f"This week's list could not be sized ({type(exc).__name__}): tried again every hour until its close.")
            print(f"DESK-FREEZE {type(exc).__name__}: {str(exc)[:300]}")
    waits = [w for w in waits if w]
    board = read_json(os.path.join(root, "dashboard", "keys", "ls_board.json"))
    key = dk.page(desk, bars, now, rule, verdict, config, lambda shown: dk.history(shown, board, record),
                  [*notes, *(f"{w[0].upper()}{w[1:]}." for w in waits)])
    files = {os.path.join(root, "results", f"desk_{name}.csv"): as_csv(getattr(desk, name), fields)
             for name, fields in FILES.items() if desk.nav}
    page = json.dumps(clean(key), separators=(",", ":"), allow_nan=False)
    replace_all({**files, os.path.join(root, "dashboard", "keys", "desk.json"): page})
    for line in replaced:
        print(f"FUNDED {line}: the real funding replaced the charge")
    for line in waits:
        print(f"WAIT {line}")
    said = f"DESK {key['as_of'] or 'not started'}: {key['status']}, rule {key['rule']}"
    if desk.nav:
        said += (f", index {desk.last['index']:.2f}, {desk.last['drawdown_pct']:.2f}% below its peak, {len(key['positions'])} "
                 f"positions, {key['live']['weeks']} weeks counted, {key['live']['missed']} missed")
    print(said)
    return code or (WAIT if waits else DONE)


def main(argv=None, clock=None, root=ROOT):
    argparse.ArgumentParser(prog="desk_run.py", description=__doc__,
                            formatter_class=argparse.RawDescriptionHelpFormatter).parse_args(argv)
    os.makedirs(os.path.join(root, "ops", "locks"), exist_ok=True)
    with open(os.path.join(root, "ops", "locks", "desk.lock"), "a", encoding="utf-8") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            print("WAIT another desk_run.py is at work")
            return WAIT
        try:
            return run(root, clock or (lambda: datetime.now(timezone.utc)))
        except (Refused, ValueError, KeyError, OSError) as exc:
            print(f"DESK-REFUSED {exc if isinstance(exc, Refused) else f'{type(exc).__name__}: {exc}'}. The book was not written")
            return REFUSED


if __name__ == "__main__":
    sys.exit(main())
