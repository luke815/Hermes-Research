"""scripts/ls2_run.py and scripts/desk_run.py on the files they share: the score record, results/ls2_ledger.csv, the results
ledger, the panel and the append's state. The history is made by the store's own puller from a fake Binance, as in
tests/test_ls2.py, and every file between the two scripts is written by one of them.
"""

import contextlib
import csv
import functools
import io
import itertools
import json
import os
import shutil
import subprocess
import sys
import unittest
from datetime import datetime, timedelta, timezone
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
for path in (REPO, os.path.join(REPO, "scripts"), HERE):
    sys.path.insert(0, path)

import numpy as np  # noqa: E402
import pandas as pd  # noqa: E402

import desk_run as dr  # noqa: E402
import ls2_run as run  # noqa: E402
import test_ls2  # noqa: E402
from regime_tester import desk as dk, ls2, ls_core as ls, results_io  # noqa: E402
from test_desk import DESK, LS2, misfits  # noqa: E402

MONDAYS = ["2026-12-21", "2026-12-28", "2027-01-04"]


def clock(day, hours):
    return datetime.fromisoformat(day).replace(tzinfo=timezone.utc) + timedelta(hours=hours)


class Verdicts(unittest.TestCase):
    def test_both_scripts_take_the_same_book(self):
        for three, funding in itertools.product(("PASS", "NOT PROVEN", "FAIL"), repeat=2):
            verdicts = {"three": three, "funding": funding}
            for first in ("ALT_LS", None):
                self.assertEqual(dk.BOOKS.get(dk.choose_rule(verdicts, first)), ls2.desk_book(verdicts), verdicts)


class Together(unittest.TestCase):
    WEEKS, setUp_files, panel = test_ls2.OnDisk.WEEKS, test_ls2.OnDisk.setUp, test_ls2.OnDisk.panel

    def setUp(self):
        self.setUp_files()
        for rel in ("scripts/desk_run.py", "ops/desk.json"):
            os.makedirs(os.path.join(self.root, os.path.dirname(rel)), exist_ok=True)
            shutil.copy(os.path.join(REPO, rel), os.path.join(self.root, rel))
        test_ls2.git(self.root, "add", "scripts", "ops")
        test_ls2.git(self.root, "commit", "-q", "-m", "desk")
        self.made = 0

    # ---- the box
    def write(self, name, payload, script="ls2_run.py", **kw):
        return results_io.write_result(name, payload, argv0=os.path.join(self.root, "scripts", script),
                                       **{"root": self.root, **kw})

    def study(self, stage, now):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = run.main(["--stage", stage], root=self.root, now=now, write=self.write)
        return code, out.getvalue()

    def make_list(self, root, rule, now):
        """desk_run.make_list with ls2_run in this process, where the fake exchange's limits and the clock are."""
        self.made += 1
        script, *args = dr.MAKERS[rule]
        self.assertEqual((script, args[0]), ("ls2_run.py", "--stage"))
        code, out = self.study(args[1], now)
        return f"{script} exit {code}: {out.strip().splitlines()[-1]}"

    def desk(self, day, hours=3.8, maker=True):
        now, out = clock(day, hours), io.StringIO()
        made = functools.partial(self.make_list, now=now) if maker else mock.Mock(side_effect=AssertionError("the list is there"))
        with mock.patch.multiple(dr, make_list=made, write_result=functools.partial(self.write, script="desk_run.py")):
            with contextlib.redirect_stdout(out):
                code = dr.main([], clock=lambda: now, root=self.root)
        return code, out.getvalue()

    def days(self, through, unpaid=None, done=True):
        """data/panel_xs through that day, with prices that go on moving after the fake exchange's last day."""
        self.panel()
        folder, rng = os.path.join(self.root, "data", "panel_xs"), np.random.default_rng(5)
        more = pd.date_range("2026-12-17", through)
        for name in sorted(os.listdir(folder)):
            frame = pd.read_csv(os.path.join(folder, name))
            steps = np.cumprod(1 + rng.normal(0, 0.03, 60))[:len(more)]
            if name == "binance_C003USDT.csv":
                continue  # it has settled
            last = frame.iloc[-1]
            late = pd.DataFrame({"date": more.strftime("%Y-%m-%d"), "close": last["close"] * steps})
            late = late.assign(high=late["close"] * 1.02, low=late["close"] * 0.98, volume_usd=last["volume_usd"],
                               volume_base=last["volume_usd"] / late["close"], oi_usd=1.0,
                               funding_rate=1e-4 * rng.integers(-3, 4))
            late.loc[late["date"] == unpaid, "funding_rate"] = np.nan
            pd.concat([frame, late]).to_csv(os.path.join(folder, name), index=False)
        os.makedirs(os.path.join(self.root, "ops"), exist_ok=True)
        with open(os.path.join(self.root, "ops", "panel_append_state.json"), "w") as handle:
            json.dump({"day": through, "done": done, "tries": {}, "gaps": []}, handle)

    def key(self, name):
        with open(os.path.join(self.root, "dashboard", "keys", f"{name}.json"), encoding="utf-8") as handle:
            return json.load(handle)

    def scored(self, three="NOT PROVEN", funding="FAIL"):
        """The study as ls2_run.py does it: its gates on one day and its score on the next. Six weeks of random prices cannot
        pass, so the verdict is put into its judge. What is written is all its own."""
        given = iter([three, funding])
        self.days("2026-12-17")
        self.assertEqual(self.study("auto", clock("2026-12-18", 2.2))[0], 0)
        self.days("2026-12-18")
        real = ls2.judge
        with mock.patch.object(ls2, "judge", lambda *a, **kw: (next(given), real(*a, **kw)[1])):
            code, out = self.study("auto", clock("2026-12-19", 2.2))
        self.assertEqual(code, 0, out)
        return run.records(self.root, "score")[0]

    # ---- the tests
    def test_from_the_score_to_the_third_list(self):
        path = self.scored()
        record = run.read_json(path)
        self.assertEqual(dk.verdicts(record), record["verdicts"])

        # Tuesday 00:50: the bars are in, the funding is not. The desk asks for the list, and ls2_run has it wait
        self.days("2026-12-21", unpaid="2026-12-21")
        code, said = self.desk("2026-12-22", 0.83)
        self.assertEqual(code, 75, said)
        self.assertRegex(said, r"WAIT there is no list for 2026-12-21; ls2_run.py exit 75: SUMMARY ls2 week 2026-12-22: waiting: "
                               r"only 0 of 45 tradeable names have their funding of 2026-12-21")
        # and while the panel is still being written neither of them is asked for anything
        self.days("2026-12-21", done=False)
        code, said = self.desk("2026-12-22", 1.83, maker=False)
        self.assertEqual((code, "WAIT Monday's bar (2026-12-21) is not complete on file" in said), (75, True), said)

        # an hour later the list is made, by ls2_run, and frozen, by the desk
        self.days("2026-12-21")
        code, said = self.desk("2026-12-22", 2.83)
        self.assertEqual(code, 0, said)
        self.assertIn("FROZEN results/desk_targets/2026-12-21.json: LS2_THREE, 9 long, 9 short, 0 left out", said)
        key = self.key("desk")
        self.assertEqual((key["status"], key["rule"], key["label"], key["headline"], key["epoch"]),
                         ("waiting", "LS2_THREE", "not_proven", "This rule is not proven.", 1))
        self.assertEqual([p["name"] for p in key["history"]["periods"]], [p["name"] for p in record["books"][0]["periods"]])
        self.assertTrue(key["history"]["periods"])

        # two weeks, a run a day. The second list is there before the desk looks, from ls2_run's own job; the third is not
        for day in pd.date_range("2026-12-23", "2027-01-06").strftime("%Y-%m-%d"):
            self.days(ls.pl.shift(day, -1))
            if day == "2026-12-29":
                self.assertEqual(self.study("week", clock(day, 2.2))[0], 0)
            code, said = self.desk(day, maker=day == "2027-01-05")
            self.assertEqual((code, "FROZEN" in said), (0, day in ("2026-12-29", "2027-01-05")), said)
        self.assertEqual(self.made, 3)  # twice on the first Tuesday, once on the last
        key = self.key("desk")
        self.assertEqual((key["status"], key["as_of"], key["live"]["weeks"], key["live"]["missed"]),
                         ("running", "2027-01-05", 2, 0))
        self.assertEqual((misfits(key, DESK), misfits(self.key("ls2"), LS2)), ([], []))
        self.assertEqual(self.key("ls2")["held_by_desk"], "three")

        # each frozen book is ten times the study's own book of that Monday, made from the same history in one go
        bars = run.load(self.root, "2027-01-06")
        weeks = [ls2.monday(bars, pd.Timestamp(t)) for t in MONDAYS]
        books = ls2.chain(weeks, lambda at: ls2.scores(ls2.signals(bars, at), at)["three"])
        with open(os.path.join(self.root, "results", "ls2_ledger.csv"), newline="") as handle:
            rows = list(csv.DictReader(handle))
        for at in weeks:
            week = f"{at.t:%Y-%m-%d}"
            frozen = run.read_json(os.path.join(self.root, "results", "desk_targets", f"{week}.json"))
            have, book = {p["contract"]: p["weight_pct"] for p in frozen["positions"]}, books[at.t]
            self.assertEqual(set(have), set(book.w.index), week)
            for name, w in book.w.items():
                self.assertAlmostEqual(have[name], 10 * w, delta=1e-9)
            self.assertAlmostEqual(frozen["hedge_pct"], 10 * book.h, delta=1e-9)
            listed = {(r["symbol"], r["side"]) for r in rows if r["week"] == week}
            self.assertEqual({(p["symbol"], p["side"]) for p in frozen["positions"]}, listed)
            self.assertEqual(results_io.verify_result(os.path.join(self.root, "results", "desk_targets", f"{week}.json"),
                                                      root=self.root), [])
        first = {p["symbol"]: p["reason"] for p in run.read_json(
            os.path.join(self.root, "results", "desk_targets", f"{MONDAYS[0]}.json"))["positions"]}
        for row in (r for r in rows if r["week"] == MONDAYS[0]):
            end = "highest" if row["side"] == "long" else "lowest"
            start = end.capitalize() if row["rank"] == "1" else f"{dk.ordinal(int(row['rank']))} {end}"
            self.assertEqual(first[row["symbol"]], f"{start} by three rankings averaged.")

        # and what the desk booked for a week is what the study makes of that book, before the costs of trading
        with open(os.path.join(self.root, "results", "desk_positions.csv"), newline="") as handle:
            booked = pd.DataFrame(csv.DictReader(handle))
        for at in weeks[:2]:
            book = books[at.t]
            want = ls.week(bars, at.t, book.w, book.h, at.risk["beta"])
            mine = booked[booked["week"] == f"{at.t:%Y-%m-%d}"]
            for part, columns in (("price", ["price_pct"]), ("funding", ["funding_pct"]),
                                  ("charges", ["missing_pct", "settled_pct"])):
                self.assertAlmostEqual(mine[columns].astype(float).to_numpy().sum(), 10 * want[part].sum(), delta=1e-8)

    def test_a_record_that_is_lost_or_unverified_stops_both(self):
        path = self.scored("PASS", "FAIL")
        self.days("2026-12-21")
        self.assertEqual(self.desk("2026-12-22")[0], 0)
        self.days("2026-12-28")
        with open(path, "rb") as handle:
            kept = handle.read()
        ledger = os.path.join(self.root, "ops", "results_ledger.jsonl")
        with open(ledger) as handle:
            lines = handle.read().splitlines(True)
        os.remove(path)
        self.assertEqual(self.study("week", clock("2026-12-29", 2.2))[0], 3)
        code, said = self.desk("2026-12-29", maker=False)
        self.assertEqual((code, "was written and is gone" in said), (2, True), said)
        with open(path, "wb") as handle:
            handle.write(kept)
        with open(ledger, "w") as handle:
            handle.writelines(line for line in lines if "_ls2_score.json" not in line)
        code, said = self.study("week", clock("2026-12-29", 2.2))
        self.assertEqual(code, 3)
        self.assertEqual(self.desk("2026-12-29", maker=False)[0], 2)
        key = self.key("desk")
        self.assertEqual((key["status"], key["as_of"], key["rule"]), ("running", "2026-12-28", "LS2_THREE"))
        with open(ledger, "a") as handle:
            handle.write(said.split("at the end of that file: ")[1])  # the line that ls2_run says is missing
        code, said = self.desk("2026-12-29")
        self.assertEqual((code, "FROZEN results/desk_targets/2026-12-28.json: LS2_THREE" in said), (0, True), said)

    def test_the_real_command_for_the_list(self):
        """desk_run.make_list starts scripts/ls2_run.py as the box does. Nothing is scored there, so it says that it waits."""
        root = os.path.join(self.root, "copy")
        for folder in ("regime_tester", "scripts", "research/outside"):
            shutil.copytree(os.path.join(REPO, folder), os.path.join(root, folder), ignore=shutil.ignore_patterns("__pycache__"))
        for rule in dk.BOOKS:
            self.assertRegex(dr.make_list(root, rule), r"^ls2_run\.py exit 75: SUMMARY ls2 week \d{4}-\d\d-\d\d: waiting: "
                                                       r"no score record, so no LS2 book is on the desk$")
        got = subprocess.run([sys.executable, "scripts/desk_run.py", "--help"], cwd=root, capture_output=True, text=True)
        self.assertEqual(got.returncode, 0, got.stderr)


if __name__ == "__main__":
    unittest.main()
