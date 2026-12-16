"""refill_panel_xs fills the interior holes append_panel_xs never asks for again (dashboard audit 2026-12-11, item 13).

The 2026-11-29..12-08 outage left a hole behind newer rows in data/panel_xs. The refill asks only for days a live
file lacks between its first and last rows, adds them through append_panel_xs.write_rows (rows already there kept
as read, nothing invented for a day with no bar), declares exactly the files it wrote, and stops on the budget or
on errors in a row so a second run asks for what is left. No network: the getter is a fake.
"""

import contextlib
import io
import json
import os
import shutil
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
sys.path.insert(0, REPO)
sys.path.insert(0, os.path.join(REPO, "scripts"))

import pandas as pd  # noqa: E402

import append_panel_xs as ap  # noqa: E402
import data_guard  # noqa: E402
import refill_panel_xs as rf  # noqa: E402

HEADER = "date,close,high,low,volume_base,volume_usd,funding_rate,oi_usd\n"


def write(path, text):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as handle:
        handle.write(text)


def read(path):
    with open(path) as handle:
        return handle.read()


def ms(day):
    return int(datetime.strptime(day, "%Y-%m-%d").replace(tzinfo=timezone.utc).timestamp() * 1000)


def bar(day, close):
    return [ms(day), "1", "9", "0.5", close, "3", 0, "4"]


def row(day, close):
    return f"{day},{close},2.0,0.5,1.0,10.0,0.0003,50000000.0\n"


def utc_today():
    return datetime.now(timezone.utc).date()  # the script's clock: date.today() is a day off east of UTC near midnight


def yesterday():
    return (utc_today() - timedelta(days=1)).isoformat()


class FakeGuard:
    """Stands in for data_guard.record_write and keeps each call."""

    def __init__(self):
        self.calls = []

    def __call__(self, rel, files, reason, root=None, manifests=None):
        self.calls.append((rel, list(files), reason))
        return {"declared": len(files)}

    @property
    def files(self):
        return [name for _rel, files, _reason in self.calls for name in files]


class Refill(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.root, True)
        self.panel = os.path.join(self.root, "panel_xs")
        os.makedirs(self.panel)
        self.guard = FakeGuard()
        self.patches = [mock.patch.object(ap, "PANEL", self.panel),
                        mock.patch.object(ap, "UNIVERSE", os.path.join(self.root, "universe.csv")),
                        mock.patch.object(data_guard, "record_write", self.guard),
                        mock.patch.object(rf, "NOBAR", os.path.join(self.root, "nobar.json")),
                        mock.patch.object(ap, "STATE", os.path.join(self.root, "panel_append_state.json"))]
        for p in self.patches:
            p.start()
            self.addCleanup(p.stop)
        write(ap.UNIVERSE, "exchange,symbol,delisted\nbinance,AAAUSDT,0\nbinance,BBBUSDT,0\nbinance,CCCUSDT,0\n"
                           "binance,NEWUSDT,0\nbinance,OLDUSDT,1\n")
        self.set_append_state(yesterday(), True)  # panel_append has finished the day: a run may go ahead
        self.aaa = HEADER + row("2026-12-01", 1.0) + row("2026-12-02", 1.1) + row("2026-12-06", 1.5) + row("2026-12-07", 1.6)
        self.bbb = HEADER + row("2026-12-06", 2.0) + row("2026-12-07", 2.1)
        self.ccc = HEADER + row("2026-12-01", 3.0) + row("2026-12-04", 3.3)
        self.old = HEADER + row("2026-11-01", 4.0) + row("2026-11-05", 4.4)
        for name, text in (("AAAUSDT", self.aaa), ("BBBUSDT", self.bbb), ("CCCUSDT", self.ccc), ("OLDUSDT", self.old)):
            write(os.path.join(self.panel, f"binance_{name}.csv"), text)
        self.urls = []

    def set_append_state(self, day, done):
        write(ap.STATE, json.dumps({"day": day, "done": done, "tries": {}, "gaps": []}))

    def getter(self, url, timeout=30):
        self.urls.append(url)
        if "AAAUSDT" in url:  # 12-03 and 12-04 exist, 12-05 does not; a bar off midnight and one after the hole are dropped
            return json.dumps([bar("2026-12-03", "1.2"), [ms("2026-12-03") + 3600000, "1", "1", "1", "7", "1", 0, "1"],
                               bar("2026-12-04", "1.3"), bar("2026-12-06", "9.9")])
        return "[]"  # CCC: the vendor has no bar for its hole

    def test_holes_are_filled_from_the_vendor_and_nothing_else_moves(self):
        with contextlib.redirect_stdout(io.StringIO()):
            out = rf.refill(getter=self.getter)
        symbols = [u.split("symbol=")[1].split("&")[0] for u in self.urls]
        self.assertEqual(symbols, ["AAAUSDT", "CCCUSDT"])  # BBB has no hole, NEW has no file, OLD is delisted
        self.assertIn(f"startTime={ms('2026-12-03')}&endTime={ms('2026-12-06') - 1}&limit=3", self.urls[0])
        frame = pd.read_csv(os.path.join(self.panel, "binance_AAAUSDT.csv"))
        self.assertEqual(frame["date"].tolist(), ["2026-12-01", "2026-12-02", "2026-12-03", "2026-12-04",
                                                  "2026-12-06", "2026-12-07"])
        self.assertEqual(frame["close"].tolist(), [1.0, 1.1, 1.2, 1.3, 1.5, 1.6])  # each bar under its own day
        added = frame[frame["date"].isin(["2026-12-03", "2026-12-04"])]
        self.assertTrue(added[["funding_rate", "oi_usd"]].isna().all().all())  # a kline has neither: left empty
        self.assertEqual(frame.loc[frame["date"] == "2026-12-06", "funding_rate"].tolist(), [0.0003])
        for name, text in (("BBBUSDT", self.bbb), ("CCCUSDT", self.ccc), ("OLDUSDT", self.old)):
            self.assertEqual(read(os.path.join(self.panel, f"binance_{name}.csv")), text, name)
        self.assertFalse(os.path.exists(os.path.join(self.panel, "binance_NEWUSDT.csv")))
        self.assertEqual(self.guard.files, ["binance_AAAUSDT.csv"])
        self.assertEqual(self.guard.calls[0][0], "data/panel_xs")
        self.assertIn("refill_panel_xs", self.guard.calls[0][2])
        self.assertEqual((out["holes"], out["days_missing"], out["calls"], out["days_added"], out["files_written"]),
                         (2, 5, 2, 2, 1))
        self.assertEqual(out["no_bar"], ["CCCUSDT 2026-12-02..2026-12-03"])
        self.assertEqual(out["partial"], ["AAAUSDT 2026-12-03..2026-12-05: 1 of 3 days no bar"])
        self.assertIsNone(out["stopped"])

        # a second dry run makes no call; CCC's run, answered with no bar, is remembered and not listed again
        calls = len(self.urls)
        again = rf.refill(getter=self.getter, dry_run=True)
        self.assertEqual(len(self.urls), calls)
        self.assertEqual(again["first_holes"], ["AAAUSDT 2026-12-05..2026-12-05"])
        self.assertEqual((again["days_missing"], again["known_no_bar"]), (1, 1))

    def test_since_and_until_bound_the_holes(self):
        out = rf.refill(getter=self.getter, since="2026-12-04", until="2026-12-05", dry_run=True)
        self.assertEqual(out["first_holes"], ["AAAUSDT 2026-12-04..2026-12-05"])
        self.assertEqual(self.urls, [])
        self.assertEqual(rf.holes({"2026-01-01", "2026-01-05"}), [("2026-01-02", "2026-01-04")])
        self.assertEqual(rf.holes({"2026-01-01", "2026-01-05"}, since="2026-01-04"), [("2026-01-04", "2026-01-04")])
        self.assertEqual(rf.holes({"2026-01-01", "2026-01-05"}, until="2026-01-02"), [("2026-01-02", "2026-01-02")])
        self.assertEqual(rf.holes({"2026-01-01"}), [])
        self.assertEqual(rf.holes(set()), [])

    def test_a_long_hole_is_asked_in_pages(self):
        self.assertEqual(rf.pieces("2020-01-01", "2024-02-08"), [("2020-01-01", "2024-02-08")])  # 1,500 days: one call
        spans = rf.pieces("2020-01-01", "2024-02-09")  # 1,501 days
        self.assertEqual(spans, [("2020-01-01", "2024-02-08"), ("2024-02-09", "2024-02-09")])
        self.assertEqual(rf.pieces("2026-12-03", "2026-12-03"), [("2026-12-03", "2026-12-03")])

    def test_errors_in_a_row_stop_the_run_and_write_nothing(self):
        names = [f"N{i}USDT" for i in range(6)]
        write(ap.UNIVERSE, "exchange,symbol,delisted\n" + "".join(f"binance,{s},0\n" for s in names))
        for s in names:
            write(os.path.join(self.panel, f"binance_{s}.csv"), HEADER + row("2026-12-01", 1.0) + row("2026-12-03", 1.0))

        def down(url, timeout=30):
            self.urls.append(url)
            raise OSError("HTTP Error 418: I'm a teapot")

        with contextlib.redirect_stdout(io.StringIO()):
            out = rf.refill(getter=down)
        self.assertEqual(len(self.urls), ap.BREAK_AFTER)  # a few requests, not one per name
        self.assertIn("errors in a row", out["stopped"])
        self.assertEqual((out["failed"], out["days_added"], self.guard.calls), (ap.BREAK_AFTER, 0, []))
        self.assertEqual(out["no_bar"], [])  # a failed call is not "no bar"

    def test_a_single_failed_call_is_named_and_the_run_asks_to_be_run_again(self):
        def flaky(url, timeout=30):
            self.urls.append(url)
            if "AAAUSDT" in url:
                raise OSError("timed out")
            return "[]"

        with contextlib.redirect_stdout(io.StringIO()):
            out = rf.refill(getter=flaky)
        self.assertIsNone(out["stopped"])  # one error, then a good call: not a stop
        self.assertEqual(out["failed"], 1)
        self.assertEqual(out["failed_runs"], ["AAAUSDT 2026-12-03..2026-12-05: timed out"])
        self.assertEqual(out["no_bar"], ["CCCUSDT 2026-12-02..2026-12-03"])  # the failed hole is not a no-bar run
        with mock.patch.object(rf, "refill", return_value=out), \
                mock.patch.object(rf, "record", return_value=("results/x.json", None)), \
                contextlib.redirect_stdout(io.StringIO()) as printed:
            self.assertEqual(rf.main([]), 75)  # exit 0 would read as done with the hole still open
        self.assertIn("FAILED refill_panel_xs", printed.getvalue())

    def test_every_no_bar_run_is_named_past_the_dry_run_cut(self):
        names = [f"N{i:02d}USDT" for i in range(rf.SHOW + 5)]
        write(ap.UNIVERSE, "exchange,symbol,delisted\n" + "".join(f"binance,{s},0\n" for s in names))
        for s in names:
            write(os.path.join(self.panel, f"binance_{s}.csv"), HEADER + row("2026-12-01", 1.0) + row("2026-12-03", 1.0))
        self.assertEqual(len(rf.refill(dry_run=True)["first_holes"]), rf.SHOW)  # the dry-run's list is cut
        with contextlib.redirect_stdout(io.StringIO()):
            out = rf.refill(getter=lambda url, timeout=30: "[]")
        self.assertEqual(out["no_bar_runs"], len(names))
        self.assertEqual(len(out["no_bar"]), len(names))  # the record names each hole left open, not the first 40
        self.assertEqual(rf.refill(dry_run=True)["known_no_bar"], len(names))  # and none is asked again next hour

    def test_the_budget_saying_stop_ends_the_run(self):
        def stop(url, timeout=30):
            self.urls.append(url)
            raise ap.BudgetStop("shared allowance full, retry in 30s")

        out = rf.refill(getter=stop)
        self.assertEqual(len(self.urls), 1)
        self.assertEqual(out["stopped"], "shared allowance full, retry in 30s")
        self.assertEqual(read(os.path.join(self.panel, "binance_AAAUSDT.csv")), self.aaa)

    def test_a_file_without_a_date_column_is_left_alone(self):
        path = os.path.join(self.panel, "binance_BBBUSDT.csv")
        text = "Date,close\n2026-12-01,1\n2026-12-05,2\n"
        write(path, text)
        with contextlib.redirect_stdout(io.StringIO()):
            out = rf.refill(getter=self.getter)
        self.assertEqual(read(path), text)
        self.assertIn("BBBUSDT: no date column", out["unreadable"])
        self.assertNotIn("binance_BBBUSDT.csv", self.guard.files)

    def test_exit_codes(self):
        base = {"stopped": None, "holes": 1}
        cases = [({**base}, ("results/x.json", None), 0), ({**base, "stopped": "budget"}, ("results/x.json", None), 75),
                 ({**base}, (None, "RuntimeError: no git"), 3)]
        for summary, recorded, code in cases:
            with mock.patch.object(rf, "refill", return_value=summary), \
                    mock.patch.object(rf, "record", return_value=recorded) as record, \
                    contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(rf.main([]), code)
            record.assert_called_once()
        with mock.patch.object(rf, "refill", return_value={"dry_run": True}) as refill, \
                mock.patch.object(rf, "record") as record, contextlib.redirect_stdout(io.StringIO()) as printed:
            self.assertEqual(rf.main(["--dry-run", "--since", "2026-11-29"]), 0)
        record.assert_not_called()
        self.assertEqual(refill.call_args.kwargs, {"since": "2026-11-29", "until": None, "dry_run": True,
                                                   "max_seconds": None})
        self.assertEqual(json.loads(printed.getvalue()), {"dry_run": True})
        with self.assertRaises(ValueError):
            rf.main(["--since", "29-11-2026"])
        # nothing to ask for: exit 0 and no results file, so the hourly scheduled run leaves nothing behind
        with mock.patch.object(rf, "refill", return_value={"live_names": 3, "holes": 0, "known_no_bar": 2,
                                                          "unreadable": []}), \
                mock.patch.object(rf, "record") as record, contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(rf.main(["--max-seconds", "420"]), 0)
        record.assert_not_called()

    def test_the_time_budget_ends_the_run_between_holes(self):
        ticks = iter([0.0, 0.0, 500.0, 500.0, 500.0])
        with contextlib.redirect_stdout(io.StringIO()):
            out = rf.refill(getter=self.getter, max_seconds=420, clock=lambda: next(ticks))
        self.assertEqual(len(self.urls), 1)  # AAA asked, then the budget is spent before CCC
        self.assertEqual(out["stopped"], "time budget 420s reached")

    def test_a_no_bar_run_is_asked_again_only_after_nobar_days(self):
        with contextlib.redirect_stdout(io.StringIO()):
            rf.refill(getter=self.getter)
        known = json.load(open(rf.NOBAR))
        self.assertIn("CCCUSDT 2026-12-02..2026-12-03", known)
        self.urls.clear()
        with contextlib.redirect_stdout(io.StringIO()):
            rf.refill(getter=self.getter)
        self.assertFalse([u for u in self.urls if "CCCUSDT" in u])  # remembered: not asked within NOBAR_DAYS
        old = (utc_today() - timedelta(days=rf.NOBAR_DAYS)).isoformat()
        write(rf.NOBAR, json.dumps({k: old for k in known}))
        self.urls.clear()
        with contextlib.redirect_stdout(io.StringIO()):
            rf.refill(getter=self.getter)
        self.assertTrue([u for u in self.urls if "CCCUSDT" in u])  # aged out: asked again

    def test_the_aging_uses_the_utc_day_in_any_timezone(self):
        # 2026-12-16: this test failed under TZ=Etc/GMT-14 while it read date.today(); the script counts in UTC
        old = (utc_today() - timedelta(days=rf.NOBAR_DAYS - 1)).isoformat()
        write(rf.NOBAR, json.dumps({"CCCUSDT 2026-12-02..2026-12-03": old}))
        self.assertEqual(list(rf.load_nobar()), ["CCCUSDT 2026-12-02..2026-12-03"])  # 13 days: still remembered
        self.assertEqual(rf.load_nobar(today=utc_today() + timedelta(days=1)), {})  # 14 days: aged out

    def test_an_overlapping_run_keeps_the_other_runs_no_bar_entries(self):
        # a hand run and the hourly run each loaded the file at their start; the later save must not drop the other's
        other = {"ZZZUSDT 2026-11-29..2026-12-05": utc_today().isoformat()}

        def getter(url, timeout=30):
            if not os.path.exists(rf.NOBAR):
                write(rf.NOBAR, json.dumps(other))  # the other run saves while this one is asking
            return self.getter(url, timeout)

        with contextlib.redirect_stdout(io.StringIO()):
            rf.refill(getter=getter)
        known = json.load(open(rf.NOBAR))
        self.assertIn("CCCUSDT 2026-12-02..2026-12-03", known)  # this run's
        self.assertIn("ZZZUSDT 2026-11-29..2026-12-05", known)  # and the other run's, kept

    def test_no_bar_runs_are_remembered_when_the_last_declaration_is_refused(self):
        def refuse(rel, files, reason, root=None, manifests=None):
            raise SystemExit(f"{rel}: no manifest; run data_guard.py snapshot {rel} first")

        with mock.patch.object(data_guard, "record_write", refuse), contextlib.redirect_stdout(io.StringIO()):
            with self.assertRaises(RuntimeError):  # the refusal still ends the run, as before
                rf.refill(getter=self.getter)
        self.assertIn("CCCUSDT 2026-12-02..2026-12-03", json.load(open(rf.NOBAR)))  # but CCC is not re-asked

    def test_a_run_waits_until_panel_append_has_finished_the_day(self):
        # the daemon rewrites the same files without a lock; its state names the day before until its first cycle of
        # the day ends, and done false while names are still being asked
        for day, done in ((yesterday(), False), ((utc_today() - timedelta(days=2)).isoformat(), True), (None, True)):
            self.set_append_state(day, done)
            with mock.patch.object(rf, "refill") as refill, mock.patch.object(rf, "record") as record, \
                    contextlib.redirect_stdout(io.StringIO()) as printed:
                self.assertEqual(rf.main(["--max-seconds", "420"]), 75)
            refill.assert_not_called()
            record.assert_not_called()
            self.assertTrue(printed.getvalue().startswith("WAITING refill_panel_xs: panel_append has not finished"))
        os.remove(ap.STATE)  # no state at all: wait too
        with mock.patch.object(rf, "refill") as refill, contextlib.redirect_stdout(io.StringIO()) as printed:
            self.assertEqual(rf.main([]), 75)
        refill.assert_not_called()
        self.assertIn("state unreadable", printed.getvalue())
        # a dry run reads and asks nothing, so it does not wait
        with mock.patch.object(rf, "refill", return_value={"dry_run": True}) as refill, \
                contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(rf.main(["--dry-run"]), 0)
        refill.assert_called_once()
        self.set_append_state(yesterday(), True)
        self.assertEqual(rf.append_done(), (True, None))


if __name__ == "__main__":
    unittest.main()
