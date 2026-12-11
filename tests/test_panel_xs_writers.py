"""The panel_xs writers must not lose data, and must declare exactly what they wrote.

The 2026-12 health posts said 'data/panel_xs: 1 files shrank ... binance_CAKEUSDT.csv'.
Three live writers could do that: high_low set high and low from whatever the
kline response held and blanked the rest, listed_pull replaced a file with its
1,500-bar fetch, and panel_append declared every live name whether it wrote it
or not. data_guard's manifest was also read, changed and replaced with no lock,
so two writers declaring at once could drop each other's entries.
"""

import contextlib
import io
import json
import os
import shutil
import sys
import tempfile
import threading
import time
import unittest
from datetime import date, datetime, timezone

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
sys.path.insert(0, REPO)
sys.path.insert(0, os.path.join(REPO, "scripts"))

import pandas as pd  # noqa: E402

import append_panel_xs as ap  # noqa: E402
import backfill_high_low as hl  # noqa: E402
import data_guard  # noqa: E402
import pull_listed_history as lp  # noqa: E402


def write(path, text):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as handle:
        handle.write(text)


def read(path):
    with open(path) as handle:
        return handle.read()


def ms(day):
    return int(datetime.strptime(day, "%Y-%m-%d").replace(tzinfo=timezone.utc).timestamp() * 1000)


class Patch:
    """Set module attributes for one test and put them back afterwards."""

    def __init__(self, test):
        self.saved = []
        test.addCleanup(self.restore)

    def set(self, module, name, value):
        self.saved.append((module, name, getattr(module, name)))
        setattr(module, name, value)

    def restore(self):
        for module, name, value in reversed(self.saved):
            setattr(module, name, value)
        self.saved = []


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


class ManifestLock(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.root, True)
        self.manifests = os.path.join(self.root, "ops", "manifests")
        self.panel = os.path.join(self.root, "data", "panel")
        for name in ("a.csv", "b.csv"):
            write(os.path.join(self.panel, name), "date,close\n2026-01-01,1\n")
        data_guard.snapshot("data/panel", self.root, self.manifests)

    def test_concurrent_record_writes_keep_both_entries(self):
        for name in ("a.csv", "b.csv"):
            with open(os.path.join(self.panel, name), "a") as handle:
                handle.write("2026-01-02,2\n")
        inside, release = threading.Event(), threading.Event()
        real_sha = data_guard._sha256

        def slow_sha(path):
            # The first writer stops after reading the manifest and before replacing it.
            if path.endswith("a.csv"):
                inside.set()
                release.wait(10)
            return real_sha(path)

        Patch(self).set(data_guard, "_sha256", slow_sha)
        errors = []

        def declare(name):
            try:
                data_guard.record_write("data/panel", [name], f"test_writer: {name} grew", self.root, self.manifests)
            except BaseException as exc:  # noqa: BLE001
                errors.append(exc)

        first = threading.Thread(target=declare, args=("a.csv",))
        first.start()
        self.assertTrue(inside.wait(10))
        second = threading.Thread(target=declare, args=("b.csv",))
        second.start()
        time.sleep(0.3)
        self.assertTrue(second.is_alive(), "the second writer must wait for the first one's manifest")
        release.set()
        first.join(10)
        second.join(10)
        self.assertEqual(errors, [])
        entries = json.loads(read(os.path.join(self.manifests, "data__panel.json")))["entries"]
        for name in ("a.csv", "b.csv"):
            self.assertEqual(entries[name]["sha256"], real_sha(os.path.join(self.panel, name)), name)
        self.assertEqual(data_guard.check("data/panel", self.root, self.manifests), [])
        self.assertTrue(os.path.exists(os.path.join(self.manifests, "data__panel.lock")))

    def test_a_file_renamed_away_during_the_walk_does_not_fail_the_check(self):
        # A writer still on the old code writes a.csv.tmp beside the data and renames it.
        write(os.path.join(self.panel, "a.csv.tmp"), "date,close\n2026-01-01,1\n2026-01-02,2\n")
        real_sha = data_guard._sha256

        def renamed(path):
            if path.endswith(".tmp"):
                os.replace(path, path[:-len(".tmp")])
                raise FileNotFoundError(path)
            return real_sha(path)

        Patch(self).set(data_guard, "_sha256", renamed)
        self.assertNotIn("a.csv.tmp", data_guard.scan(self.panel))
        self.assertEqual(data_guard.check("data/panel", self.root, self.manifests), [])  # a.csv grew: fine

    def test_record_write_refuses_what_is_not_a_file_list_in_the_directory(self):
        reason = "test_writer: one file"
        with self.assertRaises(TypeError):
            data_guard.record_write("data/panel", 0, reason, self.root, self.manifests)
        with self.assertRaises(TypeError):
            data_guard.record_write("data/panel", "a.csv", reason, self.root, self.manifests)
        with self.assertRaises(SystemExit) as caught:  # macro_pull passed its own name as the directory
            data_guard.record_write("macro_pull", ["a.csv"], reason, self.root, self.manifests)
        self.assertIn("not a directory", str(caught.exception))
        self.assertFalse(os.path.exists(os.path.join(self.manifests, "macro_pull.json")))
        outside = os.path.join(self.root, "data", "other.csv")
        write(outside, "date,close\n")
        for name in (outside, "../other.csv"):
            with self.assertRaises(SystemExit):
                data_guard.record_write("data/panel", [name], reason, self.root, self.manifests)
        with self.assertRaises(RuntimeError):  # the daemon form: logged as a cycle error, the process lives
            data_guard.declare("data/missing", ["a.csv"], reason)


class HighLowFill(unittest.TestCase):
    NAME = "binance_LINKUSDT.csv"

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.patch = Patch(self)
        self.patch.set(hl, "PANEL", self.tmp)
        self.guard = FakeGuard()
        self.patch.set(data_guard, "record_write", self.guard)
        self.path = os.path.join(self.tmp, self.NAME)

    def getter(self, bars):
        def get(url, timeout=30):
            return json.dumps([] if "endTime=" in url else bars)
        return get

    def test_an_empty_response_leaves_the_file_byte_identical(self):
        text = "date,close,high,low\n2026-12-01,1.5,2.0,1.0\n2026-12-02,1.6,,\n"
        write(self.path, text)
        before = os.stat(self.path).st_mtime_ns
        self.assertEqual(hl.backfill(self.NAME, self.getter([])), 0)
        self.assertEqual(read(self.path), text)
        self.assertEqual(os.stat(self.path).st_mtime_ns, before)
        self.assertEqual(self.guard.calls, [])

    def test_fills_a_missing_value_and_keeps_an_existing_one(self):
        write(self.path, "date,close,high,low\n"
                         "2026-12-01,1.5,5.0,1.0\n"   # both present: kept even though the vendor differs
                         "2026-12-02,1.6,,\n"         # both blank: filled
                         "2026-12-03,1.7,7.0,\n"      # high present, low blank: only low filled
                         "2026-12-04,1.8,3.0,2.0\n")  # not in the response: kept, not blanked
        bars = [[ms("2026-12-01"), "1", "9", "0.5", "1.5", "10"],
                [ms("2026-12-02"), "1", "2", "0.4", "1.6", "10"],
                [ms("2026-12-03"), "1", "8", "0.3", "1.7", "10"]]
        self.assertEqual(hl.backfill(self.NAME, self.getter(bars)), 2)
        frame = pd.read_csv(self.path).set_index("date")
        self.assertEqual(frame.loc["2026-12-01", ["high", "low"]].tolist(), [5.0, 1.0])
        self.assertEqual(frame.loc["2026-12-02", ["high", "low"]].tolist(), [2.0, 0.4])
        self.assertEqual(frame.loc["2026-12-03", ["high", "low"]].tolist(), [7.0, 0.3])
        self.assertEqual(frame.loc["2026-12-04", ["high", "low"]].tolist(), [3.0, 2.0])
        self.assertEqual(frame["close"].tolist(), [1.5, 1.6, 1.7, 1.8])
        self.assertEqual(self.guard.calls, [("data/panel_xs", [self.NAME],
                                             "high_low: missing high/low filled from Binance klines")])
        self.assertEqual(os.listdir(self.tmp), [self.NAME], "no temp file is left beside the data")
        # Nothing left to fill: a second pass neither writes nor declares.
        text = read(self.path)
        self.assertEqual(hl.backfill(self.NAME, self.getter(bars)), 0)
        self.assertEqual(read(self.path), text)
        self.assertEqual(len(self.guard.calls), 1)

    def test_a_name_that_raises_goes_to_the_back_of_the_queue(self):
        # Text in high: pandas refuses to put a number beside it, after the pages were fetched.
        write(self.path, "date,close,high,low\n2026-12-01,1.5,see note,\n2026-12-02,1.6,,\n")
        other = os.path.join(self.tmp, "binance_MMMUSDT.csv")
        write(other, "date,close\n2026-12-01,1\n")
        self.patch.set(hl, "PROGRESS", os.path.join(self.tmp, "ops", "progress.json"))
        self.patch.set(hl, "DEFERRED", os.path.join(self.tmp, "ops", "deferred.json"))
        bars = [[ms("2026-12-01"), "1", "2", "0.4", "1.5", "10"], [ms("2026-12-02"), "1", "2", "0.4", "1.6", "10"]]
        real = hl.backfill
        self.patch.set(hl, "backfill", lambda name: real(name, self.getter(bars)))
        text = read(self.path)
        with self.assertRaises(TypeError):
            hl.cycle(None)
        self.assertEqual(read(self.path), text)
        self.assertEqual(hl.pending(), ["binance_MMMUSDT.csv", self.NAME])  # the next cycle takes the other name

    def test_the_heartbeat_line_says_what_the_cycle_did(self):
        # run_loop keeps 'remaining' at the first cycle's value in the heartbeat; status_line stays current.
        self.patch.set(hl, "PROGRESS", os.path.join(self.tmp, "ops", "progress.json"))
        self.patch.set(hl, "DEFERRED", os.path.join(self.tmp, "ops", "deferred.json"))
        write(self.path, "date,close\n2026-12-01,1.5\n")
        real = hl.backfill
        self.patch.set(hl, "backfill", lambda name: real(name, self.getter([[ms("2026-12-01"), "1", "2", "0.4", "1.5", "10"]])))
        self.assertEqual(hl.cycle(None)["status_line"], f"{self.NAME}: 1 rows filled; 0 names pending")
        self.assertEqual(hl.cycle(None)["status_line"], "0 names pending")

    def test_damaged_progress_files_read_as_empty(self):
        progress = os.path.join(self.tmp, "ops", "progress.json")
        write(progress, '["binance_A')  # truncated by a full disk
        self.patch.set(hl, "PROGRESS", progress)
        self.patch.set(hl, "DEFERRED", os.path.join(self.tmp, "ops", "deferred.json"))
        write(self.path, "date,close\n2026-12-01,1\n")
        self.assertEqual(hl.pending(), [self.NAME])


class ListedPullMerge(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.root, True)
        self.panel = os.path.join(self.root, "data", "panel_xs")
        os.makedirs(self.panel)
        self.patch = Patch(self)
        self.patch.set(lp, "ROOT", self.root)
        self.patch.set(lp, "PANEL", self.panel)
        self.patch.set(lp, "PROGRESS", os.path.join(self.root, "ops", "listed_pull.json"))
        self.guard = FakeGuard()
        self.patch.set(data_guard, "record_write", self.guard)

    def test_a_merge_keeps_older_rows_and_high_low(self):
        path = os.path.join(self.panel, "binance_AAAUSDT.csv")
        write(path, "date,close,high,low,volume_base\n"
                    "2019-01-01,1.0,1.2,0.8,5.0\n"
                    "2019-01-02,1.1,1.3,0.9,6.0\n"
                    "2026-12-01,2.0,2.5,1.5,7.0\n")
        bars = [{"date": "2026-12-01", "close": 2.0, "volume_base": 7.5, "volume_usd": 15.0},
                {"date": "2026-12-02", "close": 2.2, "volume_base": 8.0, "volume_usd": 17.6}]
        funding = {"2026-12-01": {"funding_rate": 0.0003, "funding_count": 3, "funding_interval_hours": 8}}
        self.assertTrue(lp.write_bars(path, bars, funding))
        frame = pd.read_csv(path)
        self.assertEqual(list(frame.columns[:5]), ["date", "close", "high", "low", "volume_base"])
        self.assertEqual(frame["date"].tolist(), ["2019-01-01", "2019-01-02", "2026-12-01", "2026-12-02"])
        rows = frame.set_index("date")
        self.assertEqual(rows.loc["2019-01-01", ["close", "high", "low"]].tolist(), [1.0, 1.2, 0.8])
        self.assertEqual(rows.loc["2026-12-01", ["high", "low"]].tolist(), [2.5, 1.5])
        self.assertEqual(rows.loc["2026-12-01", "volume_base"], 7.5)  # the fetched value on a shared date
        self.assertEqual(rows.loc["2026-12-01", "funding_rate"], 0.0003)
        self.assertTrue(pd.isna(rows.loc["2026-12-02", "high"]))  # a new day has no high: blank, not invented
        self.assertTrue(pd.isna(rows.loc["2019-01-01", "funding_rate"]))
        text = read(path)
        self.assertFalse(lp.write_bars(path, [], funding))  # an empty fetch leaves the file alone
        self.assertEqual(read(path), text)

    def test_a_file_without_a_date_column_is_not_replaced_by_the_fetch(self):
        self.universe("AAAUSDT")
        path = os.path.join(self.panel, "binance_AAAUSDT.csv")
        text = "Date,close,high,low\n2019-01-01,1.0,1.2,0.8\n"
        write(path, text)
        self.patch.set(lp, "binance_klines", lambda symbol: [{"date": "2026-12-01", "close": 2.0, "volume_base": 1.0}])
        self.patch.set(lp, "binance_funding", lambda symbol: {})
        with contextlib.redirect_stdout(io.StringIO()):
            out = lp.cycle(None, today="2026-12-10")
        self.assertEqual(read(path), text)
        self.assertEqual((out["written"], out["skipped"], self.guard.calls), (0, 1, []))

    def universe(self, *symbols):
        write(os.path.join(self.root, "data", "universe.csv"),
              "exchange,symbol,delisted\n" + "".join(f"binance,{s},0\n" for s in symbols))

    def test_a_cycle_declares_what_it_wrote_and_an_empty_name_waits_a_day(self):
        self.universe("AAAUSDT", "BBBUSDT", "CCCUSDT", "DDDUSDT")
        # BBB failed on three days: left alone. DDD was tried before (the old progress file
        # lists every name tried) and still has no funding column: pulled again, as before.
        write(lp.PROGRESS, json.dumps({"done": ["binance_BBBUSDT", "binance_DDDUSDT"], "failed": {
            "binance_BBBUSDT": ["2026-12-01", "2026-12-02", "2026-12-03"]}}))
        write(os.path.join(self.panel, "binance_DDDUSDT.csv"), "date,close,high,low\n2026-11-30,1.0,1.1,0.9\n")
        fetched = []

        def klines(symbol):
            fetched.append(symbol)
            return [] if symbol == "CCCUSDT" else [{"date": "2026-12-01", "close": 2.0, "volume_base": 1.0}]

        self.patch.set(lp, "binance_klines", klines)
        self.patch.set(lp, "binance_funding", lambda symbol: {})
        out = lp.cycle(None, today="2026-12-10")
        self.assertEqual(fetched, ["AAAUSDT", "CCCUSDT", "DDDUSDT"])
        self.assertEqual(self.guard.files, ["binance_AAAUSDT.csv", "binance_DDDUSDT.csv"])
        self.assertEqual((out["not_retried"]["binance"], out["written"]), (1, 2))
        self.assertFalse(os.path.exists(os.path.join(self.panel, "binance_CCCUSDT.csv")))
        self.assertEqual(pd.read_csv(os.path.join(self.panel, "binance_DDDUSDT.csv"))["date"].tolist(),
                         ["2026-11-30", "2026-12-01"])
        # The same day: CCC came back empty, so it waits; nothing else is left to pull.
        # The old code called record_write with 0 here and raised TypeError.
        out = lp.cycle(None, today="2026-12-10")
        self.assertEqual((out["remaining"], out["waiting"]["binance"], out["not_retried"]["binance"]), (0, 1, 1))
        # run_loop keeps only status_line current in the heartbeat, so the counts are there too.
        self.assertEqual(out["status_line"], "nothing left to pull; given up after 3 days: binance 1; "
                                             "waiting for tomorrow: binance 1")
        self.assertEqual(fetched, ["AAAUSDT", "CCCUSDT", "DDDUSDT"])
        self.assertEqual(len(self.guard.calls), 1)
        # The next day CCC is asked again; a third empty day leaves it alone for good.
        lp.cycle(None, today="2026-12-11")
        lp.cycle(None, today="2026-12-12")
        out = lp.cycle(None, today="2026-12-13")
        self.assertEqual(fetched.count("CCCUSDT"), 3)
        self.assertEqual(out["not_retried"]["binance"], 2)

    def test_errors_in_a_row_end_the_cycle_and_are_retried_the_next_day(self):
        names = [f"N{i}USDT" for i in range(8)]
        self.universe(*names)
        fetched = []

        def down(symbol):
            fetched.append(symbol)
            raise OSError("HTTP Error 418: I'm a teapot")  # an IP ban fails every name alike

        self.patch.set(lp, "binance_klines", down)
        self.patch.set(lp, "binance_funding", lambda symbol: {})
        out = lp.cycle(None, today="2026-12-10")
        self.assertEqual(fetched, names[:lp.BREAK_AFTER])  # not one request per name in the chunk
        self.assertIn("errors in a row", out["stopped"])
        out = lp.cycle(None, today="2026-12-10")  # the next cycle asks names not yet tried today
        self.assertEqual(fetched[lp.BREAK_AFTER:], names[lp.BREAK_AFTER:2 * lp.BREAK_AFTER])

        # The vendor is back the next day: every name is pulled, none was given up on.
        self.patch.set(lp, "binance_klines", lambda symbol: [{"date": "2026-12-10", "close": 2.0, "volume_base": 1.0}])
        out = lp.cycle(None, today="2026-12-11")
        self.assertEqual((out["written"], out["not_retried"]["binance"]), (8, 0))
        self.assertEqual(sorted(self.guard.files), sorted(f"binance_{s}.csv" for s in names))
        self.assertEqual(json.loads(read(lp.PROGRESS))["failed"], {})

    def test_a_damaged_progress_file_reads_as_empty(self):
        self.universe("AAAUSDT")
        write(lp.PROGRESS, '{"done": ["binance_A')  # truncated by a full disk
        self.patch.set(lp, "binance_klines", lambda symbol: [{"date": "2026-12-01", "close": 2.0, "volume_base": 1.0}])
        self.patch.set(lp, "binance_funding", lambda symbol: {})
        out = lp.cycle(None, today="2026-12-10")
        self.assertEqual(out["written"], 1)
        self.assertEqual(json.loads(read(lp.PROGRESS))["done"], ["binance_AAAUSDT"])


class PanelAppend(unittest.TestCase):
    TODAY = date(2026, 12, 10)
    DAY = "2026-12-09"

    def setUp(self):
        self.root = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.root, True)
        self.panel = os.path.join(self.root, "panel_xs")
        os.makedirs(self.panel)
        self.patch = Patch(self)
        self.patch.set(ap, "PANEL", self.panel)
        self.patch.set(ap, "UNIVERSE", os.path.join(self.root, "universe.csv"))
        self.patch.set(ap, "STATE", os.path.join(self.root, "ops", "panel_append_state.json"))
        self.guard = FakeGuard()
        self.patch.set(data_guard, "record_write", self.guard)
        write(ap.UNIVERSE, "exchange,symbol,delisted\n" + "".join(
            f"binance,{s},0\n" for s in ("AAAUSDT", "BBBUSDT", "CCCUSDT", "DDDUSDT")) + "binance,OLDUSDT,1\n")
        header = "date,close,high,low,volume_base,volume_usd\n"
        self.aaa = header + "2026-12-07,1.5,2.0,1.0,10.0,15.0\n2026-12-08,1.6,2.1,1.1,11.0,17.6\n"
        write(os.path.join(self.panel, "binance_AAAUSDT.csv"), self.aaa)
        self.bbb = header + "2026-12-08,3.0,3.5,2.5,1.0,3.0\n2026-12-09,3.1,3.6,2.6,1.0,3.1\n"
        write(os.path.join(self.panel, "binance_BBBUSDT.csv"), self.bbb)
        self.calls = []

    def getter(self, url, timeout=30):
        symbol = url.split("symbol=")[1].split("&")[0]
        self.calls.append(symbol)
        if symbol == "AAAUSDT":
            return json.dumps([[ms(self.DAY), "1.6", "1.9", "1.4", "1.7", "12.0", 0, "20.4"]])
        if symbol == "DDDUSDT":  # listed after the day: the vendor answers with a later bar
            return json.dumps([[ms("2026-12-10"), "5", "5", "5", "5", "1", 0, "5"]])
        return "[]"

    def test_declares_only_written_files_and_skips_a_day_already_appended(self):
        out = ap.cycle(None, getter=self.getter, today=self.TODAY)
        self.assertEqual(sorted(self.calls), ["AAAUSDT", "CCCUSDT", "DDDUSDT"])  # BBB already has the day
        self.assertEqual(self.guard.files, ["binance_AAAUSDT.csv"])
        self.assertEqual(self.guard.calls[0][2], "append_panel_xs: yesterday's bar")
        text = read(os.path.join(self.panel, "binance_AAAUSDT.csv"))
        self.assertTrue(text.startswith(self.aaa), "rows already in the file are kept as they were")
        self.assertTrue(text.endswith(f"{self.DAY},1.7,1.9,1.4,12.0,20.4\n"), text)
        self.assertEqual(read(os.path.join(self.panel, "binance_BBBUSDT.csv")), self.bbb)
        for name in ("CCCUSDT", "DDDUSDT"):  # no bar for the day: no file, nothing invented
            self.assertFalse(os.path.exists(os.path.join(self.panel, f"binance_{name}.csv")))
        self.assertEqual((out["appended"], out["missing"], out["done"]), (1, 2, False))
        self.assertEqual(sorted(os.listdir(self.panel)), ["binance_AAAUSDT.csv", "binance_BBBUSDT.csv"])

        # The two names without a bar are asked again until TRIES, then reported as gaps.
        for _ in range(ap.TRIES - 1):
            out = ap.cycle(None, getter=self.getter, today=self.TODAY)
        self.assertEqual((out["done"], out["gaps"]), (True, 2))
        self.assertEqual(self.calls.count("CCCUSDT"), ap.TRIES)
        self.assertEqual(self.calls.count("AAAUSDT"), 1)
        state = json.loads(read(ap.STATE))
        self.assertEqual(state["gaps"], ["CCCUSDT", "DDDUSDT"])

        # The day is done: later cycles make no call and declare nothing.
        calls, declared = len(self.calls), len(self.guard.calls)
        out = ap.cycle(None, getter=self.getter, today=self.TODAY)
        self.assertEqual((out["calls"], len(self.calls), len(self.guard.calls)), (0, calls, declared))
        self.assertIn("done", out["status_line"])

        # A new UTC day opens a new pass.
        ap.cycle(None, getter=self.getter, today=date(2026, 12, 11))
        self.assertIn("BBBUSDT", self.calls[calls:])

    def test_a_row_lost_after_the_day_is_done_is_put_back(self):
        for _ in range(ap.TRIES):
            out = ap.cycle(None, getter=self.getter, today=self.TODAY)
        self.assertTrue(out["done"])
        path = os.path.join(self.panel, "binance_AAAUSDT.csv")
        # Another writer replaces the file from a read taken before the append.
        write(path, self.aaa)
        calls = len(self.calls)
        out = ap.cycle(None, getter=self.getter, today=self.TODAY)
        self.assertEqual(self.calls[calls:], ["AAAUSDT"])  # only the file that lost its row
        self.assertTrue(read(path).endswith(f"{self.DAY},1.7,1.9,1.4,12.0,20.4\n"))
        self.assertEqual((out["appended"], out["done"]), (1, True))

    def test_a_file_left_behind_gets_the_days_it_missed_in_one_call(self):
        # The daemon was down from 12-06: appending 12-09 alone would leave 12-07 and 12-08 as a hole.
        write(ap.UNIVERSE, "exchange,symbol,delisted\nbinance,EEEUSDT,0\nbinance,FFFUSDT,0\n")
        header = "date,close,high,low,volume_base,volume_usd\n"
        eee = header + "2026-12-05,1.0,1.1,0.9,1.0,1.0\n2026-12-06,1.1,1.2,1.0,1.0,1.1\n"
        write(os.path.join(self.panel, "binance_EEEUSDT.csv"), eee)
        write(os.path.join(self.panel, "binance_FFFUSDT.csv"), header + "2026-12-06,2.0,2.1,1.9,1.0,2.0\n")
        urls = []

        def getter(url, timeout=30):
            urls.append(url)
            bar = lambda day, close: [ms(day), "1", "9", "0.5", close, "3", 0, "4"]  # noqa: E731
            if "EEEUSDT" in url:
                return json.dumps([bar("2026-12-07", "1.2"), [ms("2026-12-07") + 3600000, "1", "1", "1", "7", "1", 0, "1"],
                                   bar("2026-12-08", "1.3"), bar(self.DAY, "1.4"), bar("2026-12-10", "9.9")])
            return json.dumps([bar("2026-12-07", "2.2")])  # FFF stopped trading on 12-07

        printed = io.StringIO()
        with contextlib.redirect_stdout(printed):
            out = ap.cycle(None, getter=getter, today=self.TODAY)
        self.assertIn("EEEUSDT: 2 closed days the file lacked before 2026-12-09 added, 2026-12-07 to 2026-12-08",
                      printed.getvalue())
        self.assertEqual(len(urls), 2)
        self.assertIn(f"startTime={ms('2026-12-07')}&endTime={ms('2026-12-10') - 1}&limit=3", urls[0])
        rows = pd.read_csv(os.path.join(self.panel, "binance_EEEUSDT.csv"))
        self.assertEqual(rows["date"].tolist(), ["2026-12-05", "2026-12-06", "2026-12-07", "2026-12-08", self.DAY])
        self.assertEqual(rows["close"].tolist()[2:], [1.2, 1.3, 1.4])  # each bar under the day it opened on
        self.assertTrue(read(os.path.join(self.panel, "binance_EEEUSDT.csv")).startswith(eee))
        fff = pd.read_csv(os.path.join(self.panel, "binance_FFFUSDT.csv"))
        self.assertEqual(fff["date"].tolist(), ["2026-12-06", "2026-12-07"])  # its last day, no invented 12-08 or 12-09
        self.assertEqual(sorted(self.guard.files), ["binance_EEEUSDT.csv", "binance_FFFUSDT.csv"])
        self.assertEqual((out["appended"], out["earlier_days"], out["missing"], out["no_bar"]), (1, 3, 1, 1))

        # FFF still has no bar for the day: asked from its new last date, then named as a gap.
        printed = io.StringIO()
        with contextlib.redirect_stdout(printed):
            for _ in range(ap.TRIES - 1):
                out = ap.cycle(None, getter=lambda url, timeout=30: urls.append(url) or "[]", today=self.TODAY)
        self.assertIn(f"symbol=FFFUSDT&interval=1d&startTime={ms('2026-12-08')}&endTime={ms('2026-12-10') - 1}&limit=2", urls[-1])
        self.assertEqual((out["done"], out["gaps"]), (True, 1))
        self.assertIn("left as a gap: FFFUSDT", printed.getvalue())

    def test_a_file_without_a_date_column_is_left_alone(self):
        # Sorting it by a date it does not have kept one row of it and wrote that over the file.
        path = os.path.join(self.panel, "binance_AAAUSDT.csv")
        text = "Date,close\n2026-12-07,1.5\n2026-12-08,1.6\n"
        write(path, text)
        printed = io.StringIO()
        with contextlib.redirect_stdout(printed):
            out = ap.cycle(None, getter=self.getter, today=self.TODAY)
        self.assertEqual(read(path), text)
        self.assertNotIn("binance_AAAUSDT.csv", self.guard.files)
        self.assertEqual(out["failed"], 1)
        self.assertIn("skip AAAUSDT: file unreadable, not rewritten", printed.getvalue())

    def test_the_heartbeat_gets_only_keys_run_loop_keeps_current(self):
        # run_loop keeps the first cycle's value of any other key, so a day or done flag would go stale.
        real = ap.cycle
        self.patch.set(ap, "cycle", lambda ctx: real(ctx, getter=self.getter, today=self.TODAY))
        beat = ap.heartbeat_cycle({"name": "panel_append"})
        self.assertEqual(sorted(beat), ["calls", "status_line"])
        self.assertEqual(beat["calls"], 3)
        self.assertTrue(beat["status_line"].startswith(f"{self.DAY} open: appended 1, 2 still without it"),
                        beat["status_line"])

    def test_errors_in_a_row_end_the_cycle_without_giving_up_on_names(self):
        names = [f"N{i}USDT" for i in range(9)]
        write(ap.UNIVERSE, "exchange,symbol,delisted\n" + "".join(f"binance,{s},0\n" for s in names))
        down = True

        def getter(url, timeout=30):
            symbol = url.split("symbol=")[1].split("&")[0]
            self.calls.append(symbol)
            if down:
                raise OSError("HTTP Error 418: I'm a teapot")  # an IP ban fails every name alike
            return json.dumps([[ms(self.DAY), "1", "2", "0.5", "1.5", "10", 0, "15"]])

        out = ap.cycle(None, getter=getter, today=self.TODAY)
        self.assertEqual(self.calls, names[:ap.BREAK_AFTER])  # a few requests, not one per name
        self.assertIn("errors in a row", out["status_line"])
        self.assertFalse(out["done"])
        # Two more failing cycles: the least-asked names go first, so no name reaches TRIES.
        ap.cycle(None, getter=getter, today=self.TODAY)
        ap.cycle(None, getter=getter, today=self.TODAY)
        self.assertEqual(sorted(self.calls), sorted(names))
        down = False
        out = ap.cycle(None, getter=getter, today=self.TODAY)
        self.assertEqual((out["appended"], out["gaps"], out["done"]), (9, 0, True))


if __name__ == "__main__":
    unittest.main()
