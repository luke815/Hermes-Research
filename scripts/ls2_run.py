"""Run LS2, the pre-registered long/short study: its gates, its one score and, after that, the weekly list for the desk.

The rules are research/outside/LS2_PREREG.md ("§" below), the calculations regime_tester/ls2.py and ls_core.py. No model,
no vendor call, no order. The history is data/panel_xs_long through 2026-11-30 and data/panel_xs after it.

Usage: sh scripts/py scripts/ls2_run.py [--stage auto|gates|score|week]
  auto   the one next step that is possible, so a daily slot walks the study through: nothing while the history is
         incomplete, then the gates, on a later run the score, then nothing
  gates  the four checks of §13, written to results/<date>_ls2_gates.json. A second run on one day keeps the first inside
         the new record (earlier). Refused once a score record exists
  score  the study, once (§14), written to results/<date>_ls2_score.json. Refused unless the newest gates record passed
         with the same code and the same data, and whenever a score record exists, also an unverified one. No figure is
         printed, and none reaches the page, before the record is on disk; a crash before that leaves nothing behind. The
         one corrected run §14 allows needs a pull request that changes this rule
  week   this Monday's list for the book §15 puts on the desk, appended to results/ls2_ledger.csv between the Monday close
         and the Tuesday entry close, once. A list that was missed is not written later

What "the same" means: the sha256 of the files in CODE, and of every value the study reads. The store's files are rebuilt
weekly, so the values are hashed and not the files: those through 2026-11-30 and, apart, those of the two weeks after it.

Every stage rewrites dashboard/keys/ls2.json from the records on disk. Prints a SUMMARY line, last.
Exit 0: done, or nothing left to do. 1: a gate failed and nothing has changed since, or a record just written does not
verify. 3: refused, also while one of the study's files is not as committed. 75: not possible yet (history incomplete,
Monday's bars not in, the week's list closed, or another run holds ops/locks/ls2.lock).
"""

from __future__ import annotations

import argparse
import csv
import fcntl
import functools
import glob
import hashlib
import io
import json
import os
import platform
import subprocess
import sys
import time
from dataclasses import replace
from datetime import datetime, timezone

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from check_panel_long import BadStore  # noqa: E402  (also puts the box's user site on the path, for pandas)
from dashboard_io import clean, write_key  # noqa: E402
from data_guard import write_atomic  # noqa: E402

import numpy as np  # noqa: E402
import pandas as pd  # noqa: E402

from regime_tester import ls2, ls_core as ls, panel_long as pl  # noqa: E402
from regime_tester.results_io import verify_result, write_result  # noqa: E402

CLASSES = "research/outside/ls2_classes.json"
CODE = ("regime_tester/ls_core.py", "regime_tester/ls2.py", "scripts/ls2_run.py", "research/outside/LS2_PREREG.md", CLASSES)
KEY, LEDGER, LOCK = "dashboard/keys/ls2.json", "results/ls2_ledger.csv", "ops/locks/ls2.lock"
STORE, PANEL = "data/panel_xs_long", "data/panel_xs"
FRAMES = ("close", "high", "low", "volume_usd", "funding")
FIELDS = ["book", "week", "side", "symbol", "rank", "score", "listed_at"]
NAMES = {"three": "Three signals", "funding": "Funding alone", "calm": "Low volatility", "age": "Listing age"}
READY_SHARE = 0.98  # of the contracts that traded on Sunday, the share that must have Monday's bar before the week's list


class Waiting(Exception):
    """Not possible yet."""


class Refused(Exception):
    """Possible, and not allowed."""


# ---------------------------------------------------------------- what the study reads, and its hashes
def code_hashes(root):
    out = {}
    for rel in CODE:
        with open(os.path.join(root, rel), "rb") as handle:
            out[rel] = hashlib.sha256(handle.read()).hexdigest()
    return out


def values_hash(bars, first, last):
    """sha256 of every value of the bars on the days first..last, by contract, whatever calendar they lie on. A contract
    without a value in those days does not count, so a coin listed later changes nothing."""
    digest, days = hashlib.sha256(), slice(first, last)
    frames = [getattr(bars, name).loc[days] for name in FRAMES]
    blocks = {name: [frame[name] for frame in frames] for name in frames[0].columns}
    blocks["BTC"] = [bars.btc_close.loc[days], bars.btc_funding.loc[days]]
    for name in sorted(blocks):
        block = np.column_stack([one.to_numpy(dtype="<f8") for one in blocks[name]])
        seen = np.flatnonzero(~np.isnan(block).all(axis=1))
        if not len(seen):
            continue
        block = np.where(np.isnan(block), np.nan, block + 0.0)[seen[0]:seen[-1] + 1]  # one kind of NaN, one zero
        digest.update(f"{name} {frames[0].index[seen[0]]:%Y-%m-%d} {len(block)}\n".encode())
        digest.update(block.tobytes())
    return digest.hexdigest()


def read_classes(root):
    with open(os.path.join(root, CLASSES), encoding="utf-8") as handle:
        return json.load(handle)


def load(root, today):
    """ls_core.load on the whole history, or Waiting with the reasons while the store is not fit for a study."""
    try:
        return ls.load(root, read_classes(root), today=today)
    except BadStore as exc:
        more = f"; and {len(exc.failures) - 5} more" if len(exc.failures) > 5 else ""
        raise Waiting("; ".join(exc.failures[:5]) + more) from None


def study_bars(root, today):
    """(bars through the last exit and nothing later, their hashes)."""
    bars, last = load(root, today), ls2.LAST_EXIT
    if bars.close.index[-1] < pd.Timestamp(last):
        raise Waiting(f"the bars end on {bars.close.index[-1]:%Y-%m-%d} and the study reads through {last}")
    close = bars.close.loc[:last]
    names = close.columns[close.notna().any()]
    bars = replace(bars, **{name: getattr(bars, name).loc[:last, names] for name in FRAMES},
                   btc_close=bars.btc_close.loc[:last], btc_funding=bars.btc_funding.loc[:last],
                   jumps=[one for one in bars.jumps if one[1] <= last])
    return bars, {"end": ls.END, "last_day": last, "through_end_sha256": values_hash(bars, None, ls.END),
                  "after_end_sha256": values_hash(bars, pl.shift(ls.END, 1), last)}


def november(root, bars, today):
    """{symbol: its closes of November 2026 in data/panel_xs} for the contracts in the bars and BTC."""
    out = {}
    for symbol in sorted({name.split("__life")[0] for name in bars.close.columns} | {"BTCUSDT"}):
        path = os.path.join(root, PANEL, f"binance_{symbol}.csv")
        if os.path.exists(path):
            days = ls.read_bars(path, today)
            days = days[(days["date"] >= ls2.OVERLAP[0]) & (days["date"] <= ls2.OVERLAP[1])]
            out[symbol] = pd.Series(days["close"].to_numpy(dtype=float), index=pd.to_datetime(days["date"].to_numpy()))
    return out


# ---------------------------------------------------------------- the records
def records(root, name):
    return sorted(glob.glob(os.path.join(root, "results", f"*_ls2_{name}.json")))


def read_json(path):
    try:
        with open(path, encoding="utf-8") as handle:
            value = json.load(handle)
    except (OSError, ValueError):
        return {}
    return value if isinstance(value, dict) else {}


def newest(root, name):
    """(the newest record, its path under root, what verify_result has against it); ({}, None, []) when there is none."""
    found = records(root, name)
    if not found:
        return {}, None, []
    return read_json(found[-1]), os.path.relpath(found[-1], root), verify_result(found[-1], root=root)


def differs(record, code, data):
    """What is no longer as it was when the record was written, by name."""
    was = record.get("code") or {}
    out = [rel for rel in code if was.get(rel) != code[rel]]
    kept = record.get("data") or {}
    return out + [f"the data ({name})" for name in data if kept.get(name) != data[name]]


def committed(root):
    """Refuses to start on files that are not the committed ones: the record would not verify, and nobody could say what ran."""
    got = subprocess.run(["git", "status", "--porcelain", "--untracked-files=all", "--", *CODE], cwd=root, capture_output=True,
                         text=True)
    if got.returncode or got.stdout.strip():
        raise Refused("not as committed: " + (", ".join(line[3:] for line in got.stdout.splitlines()) or got.stderr.strip()))


def verified(root, path):
    """What is wrong with a record just written, as a line to print, or []."""
    problems = verify_result(path, root=root)
    return [f"FAIL {os.path.relpath(path, root)} does not verify: {'; '.join(problems)}"] if problems else []


def same_code(root, code):
    """The code may be pulled while a long run works: its record would then describe files that did not make it."""
    if code_hashes(root) != code:
        raise Waiting("the study's files changed during the run; nothing written, the next run starts over")


def run_gates(root, today, write):
    if records(root, "score"):
        raise Refused("the study has been scored: nothing runs again (§14)")
    return _gates(root, today, write, code_hashes(root), *study_bars(root, today))


def _gates(root, today, write, code, bars, data):
    committed(root)
    start = time.monotonic()
    trading = [row["id"] for row in pl.read_index(os.path.join(root, STORE))
               if row["state"] == "ok" and row["last_day"] >= ls2.LAST_EXIT]
    weeks = [ls2.monday(bars, t) for t in ls2.mondays()]
    got = ls2.gates(bars, weeks, november(root, bars, today), read_classes(root).get("left_out", {}), trading)
    counted = [at.t for at in weeks if at.counted]
    passed = all(one["ok"] is True for one in got)
    payload = {"study": "LS2", "stage": "gates", "passed": passed, "gates": got, "weeks": len(counted),
               "first_week": f"{counted[0]:%Y-%m-%d}" if counted else None,
               "last_week": f"{counted[-1]:%Y-%m-%d}" if counted else None, "code": code, "data": data, "seed": ls2.SEED,
               "versions": versions(), "seconds": round(time.monotonic() - start, 1)}
    path = os.path.join(root, "results", f"{today}_ls2_gates.json")
    if os.path.exists(path):  # every gate run is kept (§13), and the file is named by its day
        before = read_json(path)
        payload["earlier"] = [*before.pop("earlier", []), before]
    same_code(root, code)
    path = write("ls2_gates", clean(payload), inputs=inputs(), date=today)
    wrong = verified(root, path)
    lines = [f"{ {True: 'OK', False: 'FAIL', None: 'SKIP'}[one['ok']]} {one['name']}: {one['detail']}" for one in got]
    lines += [*wrong, f"SUMMARY ls2 gates {today}: {'passed' if passed else 'FAILED'}, {len(counted)} weeks; "
                      f"{os.path.relpath(path, root)}"]
    return 0 if passed and not wrong else 1, lines


def run_score(root, today, write):
    """Every refusal comes before a number is computed."""
    done = records(root, "score")
    if done:
        raise Refused(f"a score record exists ({os.path.relpath(done[-1], root)}): LS2 is scored once (§14)")
    gates, path, problems = newest(root, "gates")
    if path is None:
        raise Refused("no gates record: the gates run first")
    if problems:
        raise Refused(f"{path} does not verify: {'; '.join(problems)}")
    if gates.get("passed") is not True:
        raise Refused(f"the gates of {path} did not pass")
    code = code_hashes(root)
    changed = differs(gates, code, {})
    if changed:
        raise Refused(f"changed since {path}: {', '.join(changed)}; the gates run again first")
    bars, data = study_bars(root, today)
    changed = differs(gates, code, data)
    if changed:
        raise Refused(f"changed since {path}: {', '.join(changed)}; the gates run again first")
    return _score(root, today, write, code, bars, data, path)


def _score(root, today, write, code, bars, data, gates_path):
    committed(root)
    weeks = [ls2.monday(bars, t) for t in ls2.mondays()]
    counted = [at.t for at in weeks if at.counted]
    got = ls2.score(bars, weeks)
    verdicts = {book: one["verdict"] for book, one in got["books"].items()}
    payload = {
        "study": "LS2", "stage": "score", "verdicts": verdicts, "held_by_desk": ls2.desk_book(verdicts), "bar": ls2.T_ALL,
        "weeks": len(counted), "first_week": f"{counted[0]:%Y-%m-%d}", "last_week": f"{counted[-1]:%Y-%m-%d}",
        "books": [page_book(book, one) for book, one in got["books"].items()],  # as on the page
        "singles": [{"name": NAMES[book], "mean_pct": short(one["mean_pct"]), "t": short(one["t"], 3)}
                    for book, one in got["singles"].items()],
        "spans": {book: one["spans"] for book, one in got["books"].items()},
        "weekly": {book: one["weekly"].rename_axis("week").reset_index().assign(
            week=lambda rows: rows["week"].dt.strftime("%Y-%m-%d")).to_dict("records") for book, one in got["books"].items()},
        "skipped": [{"week": f"{at.t:%Y-%m-%d}", "eligible": len(at.names)} for at in weeks if not at.counted],
        "gates": gates_path, "code": code, "data": data, "seed": ls2.SEED, "versions": versions(),
        "next_study_counts_from": 150}
    same_code(root, code)
    path = write("ls2_score", clean(plain(payload)), inputs=[*inputs(), gates_path], date=today)
    lines = [f"LS2 {one['name']}: {one['verdict']}, {one['mean_pct']:+.2f}% of a side a week, t {one['t']} against "
             f"{ls2.T_ALL} over {len(counted)} weeks" for one in payload["books"]]
    wrong = verified(root, path)
    found = ", ".join(f"{NAMES[book]} {verdict}" for book, verdict in verdicts.items())
    lines += [*wrong, f"SUMMARY ls2 score {today}: {found}; the desk takes {NAMES.get(payload['held_by_desk'], 'neither book')}; "
                      f"{os.path.relpath(path, root)}"]
    return 1 if wrong else 0, lines


def run_auto(root, today, write):
    _, done, problems = newest(root, "score")
    if problems:
        raise Refused(f"{done} does not verify: {'; '.join(problems)}; neither the page nor the desk uses it")
    if done:
        return 0, [f"SUMMARY ls2 {today}: scored in {done}, nothing left to do"]
    code = code_hashes(root)
    bars, data = study_bars(root, today)
    gates, path, problems = newest(root, "gates")
    changed = problems or differs(gates, code, data)
    if path is None or changed:
        return _gates(root, today, write, code, bars, data)
    if gates.get("passed") is not True:
        bad = [one["name"] for one in gates.get("gates", []) if one.get("ok") is False]
        return 1, [f"SUMMARY ls2 {today}: no verdict, the gates failed in {path} ({', '.join(bad)}) and neither the code "
                   "nor the data has changed since"]
    return _score(root, today, write, code, bars, data, path)


def inputs():
    """The files behind the values, for the provenance stamp. The store's index has the sha256 of each of its files."""
    return [*(f"{STORE}/{name}" for name in ("index.csv", "meta.json", "census.json")), "data/binance_listings.csv", PANEL,
            *CODE[3:]]


def versions():
    return {"python": platform.python_version(), "numpy": np.__version__, "pandas": pd.__version__}


def plain(value):
    """numpy's numbers as Python's, for json."""
    if isinstance(value, dict):
        return {key: plain(one) for key, one in value.items()}
    if isinstance(value, (list, tuple)):
        return [plain(one) for one in value]
    return value.item() if isinstance(value, np.generic) else value


# ---------------------------------------------------------------- the weekly list
def run_week(root, today, write=None):
    """Append this Monday's list. The held names are the list of the Monday before in the same file; after a Monday without
    a list the desk was flat, so nothing is held."""
    record, path, problems = newest(root, "score")
    if path is None:
        raise Waiting("no score record, so no LS2 book is on the desk")
    if problems:
        raise Refused(f"{path} does not verify: {'; '.join(problems)}")
    book = ls2.desk_book(record.get("verdicts") or {})
    if book is None:
        return 0, [f"SUMMARY ls2 week {today}: both books failed, so there is no list"]
    day = pd.Timestamp(today)
    t = day - pd.Timedelta(days=(day.weekday() - 1) % 7 + 1)  # the last Monday whose bar has closed
    week, ledger = f"{t:%Y-%m-%d}", os.path.join(root, LEDGER)
    text, rows = read_ledger(ledger)
    written = [row["listed_at"] for row in rows if row["week"] == week]
    if written:
        return 0, [f"SUMMARY ls2 week {week}: the list is in {LEDGER} since {written[0]}"]
    if day != t + ls2.DAY:
        raise Waiting(f"the list of {week} could be written until its entry close on {t + ls2.DAY:%Y-%m-%d}; the next one "
                      f"is written on {t + 8 * ls2.DAY:%Y-%m-%d}")
    bars = load(root, today)
    if bars.close.index[-1] < t or not bars.btc_close.get(t, np.nan) > 0:
        raise Waiting(f"no BTC bar of {week} yet")
    sunday = ls.traded(bars).loc[t - ls2.DAY]
    here = bars.close.loc[t, sunday.index[sunday]].notna()
    if not len(here) or here.mean() < READY_SHARE:
        raise Waiting(f"{int(here.sum())} of {len(here)} contracts have their bar of {week}")
    at = ls2.monday(bars, t)
    if not at.counted:
        return 0, [f"SUMMARY ls2 week {week}: {len(at.names)} eligible names, under {ls.MIN_NAMES}: no list (§2)"]
    score = ls2.scores(ls2.signals(bars, at), at)[book]
    before = t - 7 * ls2.DAY
    last = [row for row in rows if row["book"] == book and row["week"] == f"{before:%Y-%m-%d}"]
    longs, shorts = ls.pick(score, *([ls.contract(bars, row["symbol"], before) for row in last if row["side"] == side]
                                     for side in ("long", "short")))
    order = score.sort_index().sort_values(ascending=False, kind="stable").index.tolist()  # pick's own order
    place = {side: {name: i for i, name in enumerate(ranking, 1)}
             for side, ranking in (("long", order), ("short", order[::-1]))}
    out = io.StringIO()
    writer = csv.DictWriter(out, fieldnames=FIELDS, lineterminator="\n")
    if not text:
        writer.writeheader()
    for side, names in (("long", longs), ("short", shorts)):
        for name in names:
            writer.writerow({"book": book, "week": week, "side": side, "symbol": name.split("__life")[0][:-len("USDT")],
                             "rank": place[side][name], "score": f"{score[name]:.6f}", "listed_at": today})
    os.makedirs(os.path.dirname(ledger), exist_ok=True)
    write_atomic(ledger, lambda handle: handle.write(text + out.getvalue()))  # the weeks before keep their bytes
    paid = int(bars.funding.loc[t, at.names].notna().sum())
    return 0, [f"SUMMARY ls2 week {week}: {NAMES[book]}, {len(longs)} longs and {len(shorts)} shorts of {len(at.names)} "
               f"eligible names; {paid} of them have their funding of {week}; {LEDGER}"]


def read_ledger(path):
    """(the file's text, its rows). A file that is not this ledger is refused rather than added to."""
    if not os.path.exists(path):
        return "", []
    with open(path, newline="", encoding="utf-8") as handle:
        text = handle.read()
    reader = csv.DictReader(io.StringIO(text))
    rows = list(reader)
    if reader.fieldnames != FIELDS or (text and not text.endswith("\n")):
        raise Refused(f"{LEDGER} has other columns or a cut last line: not written to")
    return text, rows


# ---------------------------------------------------------------- the page's key
def short(value, digits=4):
    """A rounded number, or None for a missing one."""
    return None if value is None or not np.isfinite(value) else round(float(value), digits) + 0.0


def page_book(book, got):
    """One book of the key, from ls2.score's result. Percentages are of one side."""
    every = got["spans"]["all"]
    return {"id": book, "name": NAMES[book], "verdict": got["verdict"], "mean_pct": short(every["mean_pct"]),
            "ci_pct": [short(one) for one in every["ci_pct"]], "t": short(every["t"], 3),
            "sharpe": short(every["sharpe"], 3), "sd_pct": short(every["sd_pct"]),
            "worst_week_pct": short(every["worst_week_pct"]),
            "cost_pct": short(every["trading_cost_pct"]),
            "periods": [{"name": name, "weeks": one["weeks"], "mean_pct": short(one["mean_pct"]), "t": short(one["t"], 3)}
                        for name, one in ((name, got["spans"].get(name)) for name, _, _ in ls2.PERIODS) if one],
            "conditions": got["conditions"], "split": {part: short(one) for part, one in every["split_pct"].items()},
            "quintiles_pct": [short(one) for one in every["fifths_pct"]]}


def progress(root):
    """Contracts in the long store and in all, from its own files: all of them once a round through END is finished."""
    store = os.path.join(root, STORE)
    meta, census = read_json(os.path.join(store, "meta.json")), read_json(os.path.join(store, "census.json")).get("symbols")
    if not census:
        return {"done": None, "total": None}
    whole = (meta.get("complete_to") or "") >= ls.END
    return {"done": len(census) if whole else len(set(meta.get("done") or ()) & set(census)), "total": len(census)}


def page(root, today, waiting=None):
    """dashboard/keys/ls2.json, from the verified records on disk."""
    score, _, against_score = newest(root, "score")
    gates, _, against_gates = newest(root, "gates")
    out = {"schema": 1, "as_of": today, "stage": "data", "data": progress(root), "gates": [], "weeks": None,
           "first_week": None, "last_week": None, "bar": ls2.T_ALL, "held_by_desk": None, "books": [], "singles": []}
    if gates and not against_gates:
        out["stage"] = "gates_passed" if gates.get("passed") is True else "gates_failed"
        out["gates"] = [{key: one.get(key) for key in ("name", "ok", "detail")} for one in gates.get("gates", [])]
    elif waiting and out["data"]["total"] and out["data"]["done"] == out["data"]["total"]:
        out["gates"] = [{"name": "Data", "ok": False, "detail": waiting}]  # every contract is there and the store is refused
    if score and not against_score:
        out["stage"] = "scored"
        out.update({key: score.get(key) for key in ("weeks", "first_week", "last_week", "held_by_desk", "books", "singles")})
    return out


STAGES = {"auto": run_auto, "gates": run_gates, "score": run_score, "week": run_week}


def main(argv=None, root=ROOT, now=None, write=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--stage", choices=sorted(STAGES), default="auto", help="see the head of this file")
    stage = parser.parse_args(argv).stage
    today = (now or datetime.now(timezone.utc)).strftime("%Y-%m-%d")
    write = write or functools.partial(write_result, root=root)
    os.makedirs(os.path.dirname(os.path.join(root, LOCK)), exist_ok=True)
    with open(os.path.join(root, LOCK), "a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            print(f"SUMMARY ls2 {today}: another run holds {LOCK}")
            return 75
        waiting = None
        try:
            code, lines = STAGES[stage](root, today, write)
        except Waiting as exc:
            waiting = str(exc)
            code, lines = 75, [f"SUMMARY ls2 {stage} {today}: waiting: {exc}"]
        except Refused as exc:
            code, lines = 3, [f"REFUSED ls2 {stage} {today}: {exc}"]
        write_key(os.path.join(root, KEY), page(root, today, waiting))
    print("\n".join(lines))
    return code


if __name__ == "__main__":
    sys.exit(main())
